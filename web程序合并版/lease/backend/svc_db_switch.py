"""数据库切换与新建（从 services.py 拆出，2026-11-17）。

选库 / 切库 / 建库 / 账号搬迁。

**红线**：切换前必须走 `inspect_database_file` 只读探活（表齐全 +
integrity_check 通过），**不得**只判 os.path.exists —— 否则切到空壳库
会让登录与列表接口大面积 500。
"""
import os
import sqlite3
import datetime
import shutil
import time

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug

def inspect_database_file(db_path: str) -> Tuple[bool, str, dict]:
    """只读探活校验一个候选数据库文件，**不切换、不写库**。

    依次校验：路径合法性 → 文件存在 → 是文件而非目录 → 可读（权限）→
    SQLite 文件头 → 只读打开 → 完整性检查 → 核心表齐全。

    ⚠️ 必须用 `file:...?mode=ro` 只读 URI 打开：用普通 sqlite3.connect 碰到
    路径写错/文件不存在时会**自动创建一个空库**，于是「校验」反而把垃圾文件
    变成了合法空库，后续一切静默失败。

    Args:
        db_path: 候选库路径（允许相对路径，内部统一转绝对路径）

    Returns:
        (ok, err, info)；ok=False 时 err 为可直接展示给用户的中文提示；
        info 恒返回（失败时也可能带 path/size 便于提示），键：
        path / size / tables / missing / integrity
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import REQUIRED_DB_TABLES, _SQLITE_MAGIC
    info: dict = {}
    raw = (db_path or "").strip()
    if not raw:
        return False, "数据库路径不能为空", info
    if os.path.splitext(raw)[1].lower() != ".db":
        return False, "仅支持 .db 数据库文件", info

    target = os.path.abspath(raw)
    info["path"] = target

    if not os.path.exists(target):
        return False, f"数据库文件不存在: {target}", info
    if os.path.isdir(target):
        return False, f"所选路径是一个文件夹，不是数据库文件: {target}", info
    if not os.path.isfile(target):
        return False, f"所选路径不是普通文件: {target}", info

    # 权限：Windows 上 os.access 对 ACL 判定较弱，但目录不可读仍能挡住一部分，
    # 真正的兜底是下面 sqlite 只读打开时的异常。
    if not os.access(target, os.R_OK):
        return False, f"没有读取该文件的权限，请检查文件属性或以管理员身份运行: {target}", info
    try:
        info["size"] = os.path.getsize(target)
    except OSError:
        info["size"] = None

    # 空文件 / 非 SQLite 容器：直接看文件头，比让 sqlite 报错更直白
    try:
        with open(target, "rb") as f:
            head = f.read(16)
    except PermissionError:
        return False, f"没有读取该文件的权限: {target}", info
    except OSError as e:
        return False, f"读取数据库文件失败: {e}", info
    if not head:
        return False, f"所选文件为空（0 字节），不是有效的数据库: {target}", info
    if not head.startswith(_SQLITE_MAGIC):
        return False, f"所选文件不是 SQLite 数据库（文件头不匹配）: {target}", info

    uri = "file:" + target.replace("\\", "/").replace("?", "%3f").replace("#", "%23") + "?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5)
        cur = conn.execute("PRAGMA integrity_check")
        row = cur.fetchone()
        integrity = (row[0] if row else "") or ""
        info["integrity"] = integrity
        if integrity.lower() != "ok":
            return False, f"数据库文件已损坏（完整性检查未通过: {integrity}），本次未做任何修改", info

        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in cur.fetchall()}
        info["tables"] = sorted(tables)
        missing = [t for t in REQUIRED_DB_TABLES if t not in tables]
        info["missing"] = missing
        if missing:
            return False, ("该数据库缺少必要的业务表（" + "、".join(missing)
                           + "），不是本系统的数据库文件，本次未做任何修改"), info
    except sqlite3.DatabaseError as e:
        # 「无法打开数据库 / 文件不是数据库」在这一层兜住
        return False, f"数据库无法打开，可能已损坏或格式不合法: {e}", info
    except Exception as e:
        return False, f"数据库校验失败: {e}", info
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    return True, "", info

def _list_windows_drives():
    """枚举本机**真实存在**的盘符根目录（与 water 版同口径）。

    不硬编码盘符：只挂 C/D 的老机器不该显示一堆点不动的空按钮，
    而有 H/J/U 盘的机器（H 盘放项目是常见布局）不该漏掉真盘。
    非 Windows 或系统接口失败时回退 os.path.isdir 扫 A~Z。
    """
    drives = []
    try:
        if os.name == "nt":
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()   # 位掩码，第 0 位 = A:
            drives = [f"{chr(65 + i)}:\\" for i in range(26) if mask & (1 << i)]
        else:
            drives = ["/"]
    except Exception:
        drives = []
    if not drives:
        drives = [f"{chr(65 + i)}:\\" for i in range(26) if os.path.isdir(f"{chr(65 + i)}:\\")]
    return [p for p in drives if os.path.isdir(p)]

def _build_db_places(target, default_dir):
    """生成「常用位置」快捷按钮（与 water 版 `_build_places` 同口径）。

    2026-10-15 对齐参考实现，补齐三项此前缺失的能力：
      1. **label**：原来只给一串裸路径，按钮上显示的是整条绝对路径，
         长路径撑爆按钮宽度、看不出是"哪个盘/哪个目录"；现在显示
         「默认数据目录」「桌面」「D:\\」这类短标签，完整路径留在 title。
      2. **完整盘符**：原来只给上级目录与项目目录，桌面/文档/下载/各盘符全缺，
         用户找不到库放在 D 盘还是移动硬盘时没有入口。
      3. **disabled + reason**：盘位已分配但设备未插入（如空光驱位、移动硬盘拔了）
         时，**列出来并置灰**说明原因，而不是凭空消失让用户猜。

    按 realpath 去重：盘符大小写、8.3 短名会让同一位置出现两个按钮。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import PROJECT_DIR
    places = []
    seen = set()

    def add(label, path):
        canon = os.path.realpath(os.path.normpath(os.path.abspath(path)))
        key = canon.rstrip("\\/").lower()
        if key in seen:
            return
        seen.add(key)
        places.append({"label": label, "path": canon, "disabled": False, "reason": ""})

    add("默认数据目录", default_dir)
    add("项目根目录", PROJECT_DIR)
    add("项目上级", os.path.dirname(PROJECT_DIR))

    # 桌面 / 文档 / 下载：支持中文重定向名（OneDrive 接管时目录名会被改成中文）
    home = os.path.expanduser("~")
    for label, subs in (("桌面", ("Desktop", "桌面")),
                        ("文档", ("Documents", "文档")),
                        ("下载", ("Downloads", "下载"))):
        for sub in subs:
            p = os.path.join(home, sub)
            if os.path.isdir(p):
                add(label, p)
                break

    for p in _list_windows_drives():
        add(p, p)

    # 已分配但插不进内容的盘位：置灰列出
    if os.name == "nt":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
        except Exception:
            mask = 0
        for i in range(26):
            if not (mask & (1 << i)):
                continue
            canon = f"{chr(65 + i).upper()}:\\"
            if canon.rstrip("\\").lower() in seen or os.path.isdir(canon):
                continue
            seen.add(canon.rstrip("\\").lower())
            places.append({"label": canon, "path": canon, "disabled": True,
                           "reason": "盘符已分配但设备未插入或不可读"})
    return places

def list_db_dir_entries(dir_path: str = "") -> dict:
    """列举一个目录下的条目，供「选择数据库」的文件浏览器逐级浏览。

    与 water 系统的同名能力保持一致的前端交互：只列目录与 .db 文件，
    双击目录进入下一级，单击 .db 文件即选中；不可用项置灰并给出原因。

    ⚠️ 只做「列举」，不做任何筛选式鉴权：调用方是仅管理员可达的
    「选择数据库」接口，换机迁移 / 网盘库本就允许浏览项目目录之外的位置
    （与 _validate_admin_db_path 的审计口径一致）。

    Args:
        dir_path: 目标目录；留空则用当前库所在目录，再退回项目 Data 目录

    Returns:
        {path, parent, places:[{label,path,disabled,reason}],
         entries:[{name, path, type, size, mtime, usable, reason}]}
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import PROJECT_DIR_DATA, get_db_path
    default_dir = os.path.dirname(os.path.abspath(get_db_path() or ".")) or PROJECT_DIR_DATA
    raw = (dir_path or "").strip()
    # 去掉资源管理器「复制文件地址」常带的成对引号，否则会被判成目录不存在
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    if not raw:
        raw = default_dir
    target = os.path.realpath(os.path.normpath(os.path.abspath(raw)))
    result = {"path": target, "parent": None, "places": [], "entries": []}

    if not os.path.exists(target):
        raise FileNotFoundError(f"目录不存在（可能盘符未插入或路径输入有误）: {target}")
    if not os.path.isdir(target):
        raise NotADirectoryError(f"所选路径不是文件夹: {target}")
    if not os.access(target, os.R_OK):
        raise PermissionError(f"没有读取该目录的权限: {target}")

    parent = os.path.dirname(target)
    result["parent"] = parent if parent and parent != target else None
    result["places"] = _build_db_places(target, default_dir)

    try:
        names = os.listdir(target)
    except PermissionError:
        raise PermissionError(f"没有读取该目录的权限: {target}")
    except OSError as e:
        raise OSError(f"读取目录失败: {e}")

    entries = []
    for name in names:
        full = os.path.join(target, name)
        try:
            is_dir = os.path.isdir(full)
        except OSError:
            is_dir = False
        if is_dir:
            item = {"name": name, "path": full, "type": "dir",
                    "size": None, "mtime": None, "usable": True, "reason": ""}
            # 目录也要探测可进入性：System Volume Information 等目录
            # 列表里显示得出、却双击就报「无权访问」，等于给了个点不动的入口。
            if not os.access(full, os.R_OK | os.X_OK):
                item["usable"] = False
                item["reason"] = "没有访问该文件夹的权限"
            else:
                try:
                    with os.scandir(full):
                        pass
                except PermissionError:
                    item["usable"] = False
                    item["reason"] = "没有访问该文件夹的权限"
                except OSError as ex:
                    item["usable"] = False
                    item["reason"] = f"无法打开该文件夹：{ex}"
            entries.append(item)
            continue
        if not name.lower().endswith(".db"):
            continue  # 非 .db 文件不展示，避免误选
        item = {"name": name, "path": full, "type": "file",
                "size": None, "mtime": None, "usable": False, "reason": ""}
        try:
            item["size"] = os.path.getsize(full)
            item["mtime"] = datetime.datetime.fromtimestamp(
                os.path.getmtime(full)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            pass
        ok, err, _ = inspect_database_file(full)
        item["usable"] = ok
        item["reason"] = err
        entries.append(item)

    entries.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    result["entries"] = entries
    return result

def switch_database(db_path: str) -> Tuple[bool, str]:
    """切换数据库文件（系统设置-选择数据库）

    ⚠️ 先校验后切换（2026-10-15）：原实现只判 os.path.exists，切到一个
    非 SQLite 文件或缺表的空壳库也会「切换成功」，随后登录与列表接口大面积 500。
    现在切前走 inspect_database_file，只读探活全部通过才动 DB_PATH；
    任一环节失败都保持原库连接与配置不变。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import ConfigManager
    try:
        ok, err, info = inspect_database_file(db_path)
        if not ok:
            return False, err
        target = info["path"]
        ConfigManager.set_database_path(target)
        DatabaseUtils.set_db_path(target)
        DatabaseUtils._money_migrated = None
        return True, f"数据库切换成功: {target}"
    except Exception as e:
        return False, f"切换失败: {str(e)}"

def _read_all_accounts() -> List[tuple]:
    """读当前库全部账号（原始行：(id, username, password_hash, role)）。

    必须在切库**之前**调用，切库后读到的就是新库了。
    """
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        cur = DatabaseUtils.execute_query(
            conn, "SELECT id, username, password, role FROM users")
        return list(cur.fetchall()) if cur else []
    except Exception as e:
        log_warning(f"_read_all_accounts: 读取账号失败: {e}")
        return []
    finally:
        if conn:
            try:
                DatabaseUtils.close_connection(conn)
            except Exception as e:
                log_debug(f"_read_all_accounts: 关闭连接失败: {e}")

def _write_accounts_into(target_db_path: str, accounts: List[tuple]) -> int:
    """把账号原样写入目标库（先清空 users，保留原 id 与密码哈希）。

    ⚠️ 不能用 INSERT OR IGNORE：新库由 create_empty_database 播种了一个默认 admin，
    它与原库 admin 的 id 和密码哈希都不同，UNIQUE(username) 冲突会让原库记录被跳过，
    于是 token 里的 sub=user_id 和 pwd 签名都对不上 → 依旧 401。
    实测证据：源 admin id=7/hash 87 字符被新库 id=1/hash 83 字符顶掉，
    只因两者恰好都是 admin/admin 才没暴露问题。

    Args:
        target_db_path: 目标库路径（可直接用 sqlite3 连，不必先是当前库）
        accounts: _read_all_accounts() 的返回值

    Returns:
        实际写入的账号数（0 表示未做修改，调用方应据此保留默认 admin）
    """
    if not accounts:
        return 0
    dst_conn = None
    try:
        dst_conn = sqlite3.connect(target_db_path, timeout=10)
        dst_conn.execute(
            "CREATE TABLE IF NOT EXISTS users ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " username TEXT NOT NULL UNIQUE,"
            " password TEXT NOT NULL,"
            " role TEXT NOT NULL)")
        dst_conn.execute("DELETE FROM users")
        n = 0
        for r in accounts:
            dst_conn.execute(
                "INSERT INTO users (id, username, password, role) VALUES (?, ?, ?, ?)",
                (int(r[0]), str(r[1]), str(r[2]), str(r[3])))
            n += 1
        dst_conn.commit()
        return n
    except Exception as e:
        try:
            if dst_conn:
                dst_conn.rollback()
        except Exception as e:
            log_warning(f"_write_accounts_into: 回滚失败（目标连接可能已损坏）: {e}")
        log_warning(f"_write_accounts_into: 账号写入失败: {e}")
        return 0
    finally:
        if dst_conn:
            try:
                dst_conn.close()
            except Exception as e:
                log_debug(f"_write_accounts_into: 关闭目标连接失败: {e}")

def carry_over_user_accounts(target_db_path: str) -> Tuple[bool, str]:
    """把当前库账号搬到指定库（供「创建数据库」成功路径调用）。

    背景（2026-09-18 修复）：「创建数据库」成功后会自动切到新库，而新库只有默认
    admin/admin。当前登录账号（自定义管理员或操作员）在新库中不存在，于是
    auth.get_current_user 立即抛 401「账号不存在或已被删除，请重新登录」——
    用户被强制登出，且旧 token 失效后连切回原库都做不到，等于把用户锁在新空库里。

    注意：本函数读的是**当前**库，因此必须在切库动作之前或紧随其后由调用方
    自行把握顺序。实际使用中 create_database 会先 _read_all_accounts() 缓存，
    再建库，最后 _write_accounts_into()，避免切换后读到空库。

    Args:
        target_db_path: 目标库路径

    Returns:
        (ok, 说明)
    """
    accounts = _read_all_accounts()
    if not accounts:
        return False, "当前库中没有可同步的账号"
    n = _write_accounts_into(target_db_path, accounts)
    if n <= 0:
        return False, "账号写入目标库失败"
    names = ", ".join(str(r[1]) for r in accounts)
    return True, f"已同步当前库账号 {n} 个：{names}"

def create_database(db_path: str, current_user: Optional[dict] = None) -> Tuple[bool, str]:
    """创建新的空白数据库并切换

    ⚠️ 已存在守卫（2026-09-18 加固）：本函数是「系统设置 → 创建数据库」的落地实现，
    语义是**新建**，绝不允许覆盖已有库 —— 底层 create_empty_database 对已存在库会
    DROP 重建 contracts/rent_records/tenants，是销毁性操作。历史缺陷：对已有库误点
    本按钮会静默清空合同/租金/承租人数据，且因默认数据已存在而报出「初始化存在问题」
    的误导性错误。现在前置拦截，已存在即返回明确提示，不做任何修改。

    ⚠️ 账号延续（2026-09-18 修复）：成功路径中会把当前库账号复制进新库，
    避免切换后当前登录用户在新库不存在而被 401 踢出（详见 carry_over_user_accounts）。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import ConfigManager
    try:
        target = os.path.abspath((db_path or "").strip())
        if os.path.exists(target):
            return False, (f"数据库创建失败: 目标文件已存在（{target}）。"
                           "为避免覆盖已有数据，本次未做任何修改。"
                           "如需使用该库请点「选择数据库」；如需新建请换一个未被占用的文件名。")
        # 切换前先抓出当前账号：切换后 get_connection 读到的就是空库了
        accounts_note = ""
        saved_accounts = _read_all_accounts()

        # allow_existing 保持默认 False：即便上面判断后被并发抢先创建，底层也会再拦一次
        ok, results = DatabaseUtils.create_empty_database(db_path=db_path)
        if not ok:
            # 只挑真正有价值的行（跳过表结构明细等噪声），避免把无意义内容拼进用户提示
            detail = [str(r).strip() for r in results
                      if str(r).strip().startswith(("❌", "⚠️"))]
            msg = "；".join((detail or [str(r) for r in results[-3:]])[-3:])
            return False, f"数据库创建失败: {msg}"

        # 新库已落盘：把原库账号整体搬迁进来（保留原 id 与密码哈希，详见 _write_accounts_into）
        if saved_accounts:
            n = _write_accounts_into(target, saved_accounts)
            if n > 0:
                accounts_note = f"，已同步 {n} 个账号（含当前登录账号）"
            else:
                log_warning("create_database: 账号同步未生效，新库仅保留默认 admin/admin")

        ConfigManager.set_database_path(db_path)
        DatabaseUtils.set_db_path(db_path)
        DatabaseUtils._money_migrated = None
        return True, f"数据库创建成功并已切换: {target}{accounts_note}（默认账号 admin/admin）"
    except Exception as e:
        return False, f"创建数据库失败: {str(e)}"
