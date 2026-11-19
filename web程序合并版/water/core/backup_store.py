# -*- coding: utf-8 -*-
"""维护模式与备份 / 恢复 / 重置

第三批 · Task #20：从 `core/web_data.py` **零行为变更**抽取（纯搬运，函数体逻辑一字未改）。

维护模式与备份 / 恢复 / 重置 —— 维护模式开关与全局写锁、数据库备份/列举/删除/恢复、重置为初始状态。

抽取约定（改动前必读，否则会静默改变行为）：
  1. 函数体逐字搬运，只把「仍留在 web_data.py 里的名字」写成 `_wd.<name>`，**运行期**才查表。
     这样 `wd.DB_PATH = <副本>` 这类在测试里对 web_data **模块属性**的重新赋值依然生效
     （若在导入期把值拷进来，后续赋值就传导不到本模块）。
  2. 共享可变状态（`_login_lock` / `_maintenance` / `_write_lock` / `_last_status_refresh`
     / `DB_PATH` / `BACKUP_DIR` 等）**一律留在 web_data.py**，本模块只引用 ——
     尤其锁对象必须全局唯一，否则 `with lock:` 会各锁各的、完全失效。
  3. 公共入口由 web_data.py 末尾统一 re-export，
     `from core import web_data as wd; wd.xxx(...)` 的调用方式与导入路径保持不变。
  4. `from core import web_data as _wd` 绑定放在**文件末尾**（见文末注释）：
     这样无论先 import web_data 还是先 import 本模块，环状导入都不会撞上
     「半初始化模块缺属性」。
"""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

class MaintenanceInProgress(RuntimeError):
    """维护模式（如数据库恢复）进行中，写操作已被拒绝。"""


def in_maintenance():
    """当前是否处于维护模式。"""
    return bool(_wd._maintenance["active"])


def _assert_writable():
    """写操作前置检查：维护期间直接拒绝（fail-fast，不占用连接、不排队等待）。"""
    if _wd._maintenance["active"]:
        raise MaintenanceInProgress(
            f"系统正在维护中（{_wd._maintenance['reason']}），写操作已暂停，请稍后重试")


@contextmanager
def maintenance_mode(reason="数据库维护"):
    """维护模式上下文：置位开关 → 取全局写锁（等在途写收尾）→ 执行 → 复位。

    不可重入：已在维护中再进入会直接报错，避免嵌套释放把开关提前清掉。
    """
    with _wd._maintenance_lock:
        if _wd._maintenance["active"]:
            raise MaintenanceInProgress(f"已有维护任务正在进行（{_wd._maintenance['reason']}）")
        _wd._maintenance["active"] = True
        _wd._maintenance["reason"] = reason
    try:
        with _wd._write_lock:
            yield
    finally:
        with _wd._maintenance_lock:
            _wd._maintenance["active"] = False
            _wd._maintenance["reason"] = ""


def _table_counts(conn):
    """统计核心表行数；单表失败不影响其它表（返回 None 占位）。"""
    out = {}
    for t in _wd.KEY_TABLES:
        try:
            out[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.Error:
            out[t] = None
    return out


def backup_database():
    """使用 sqlite3.backup 备份数据库到 backups/ 目录。

    2026-10-01（第二批，实测发现）：文件名时间戳只有**秒级**精度，同一秒内的第二次备份
    会**同名覆盖**第一次。这在「从备份恢复」路径上是致命缺陷——
    restore_database() 会先做一次强制自动备份，如果它与用户要恢复的那个备份文件同名，
    就会先把好备份覆盖成当前（出问题）的状态，再"恢复"出一模一样的坏数据，还提示成功。
    这里加唯一化后缀，保证**绝不覆盖任何已存在的备份文件**。
    """
    os.makedirs(_wd.BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"water_electricity_backup_{ts}"
    dest = os.path.join(_wd.BACKUP_DIR, base + ".db")
    seq = 1
    while os.path.exists(dest):          # 同秒重复备份：加序号，绝不覆盖已有备份
        dest = os.path.join(_wd.BACKUP_DIR, f"{base}_{seq}.db")
        seq += 1
    src = sqlite3.connect(_wd.DB_PATH)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    settings = _wd.get_settings()
    settings["last_backup_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _wd.save_settings(settings)
    return dest


def list_backups():
    if not os.path.exists(_wd.BACKUP_DIR):
        return []
    files = [f for f in os.listdir(_wd.BACKUP_DIR) if f.endswith(".db")]
    files.sort(reverse=True)
    return [{"name": f, "path": os.path.join(_wd.BACKUP_DIR, f),
             "size": os.path.getsize(os.path.join(_wd.BACKUP_DIR, f)),
             "mtime": datetime.fromtimestamp(os.path.getmtime(os.path.join(_wd.BACKUP_DIR, f))).strftime("%Y-%m-%d %H:%M:%S")}
            for f in files]


def delete_backup(name, username=""):
    """删除指定备份文件（仅限 BACKUP_DIR 内的 .db 文件，防路径穿越）

    2026-11-17：补**审计追踪**。此前删除备份是**破坏性且无痕**的操作 ——
    实测 2026-11-17 20:45 有 4 份备份被删除，operation_logs 里查不到任何记录，
    事后无法判断是谁、何时、删了哪一份。现在删除成功即写一条操作日志
    （含文件名与体积），让破坏性操作可追溯。
    """
    base = os.path.basename(name or "")
    if not base.endswith(".db"):
        return False, "非法的备份文件名"
    path = os.path.join(_wd.BACKUP_DIR, base)
    # 双保险：规范化后必须仍落在 BACKUP_DIR 下，杜绝 ../ 穿越
    if os.path.dirname(os.path.realpath(path)) != os.path.realpath(_wd.BACKUP_DIR):
        return False, "非法的备份路径"
    if not os.path.exists(path):
        return False, "备份文件不存在"
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    try:
        os.remove(path)
    except OSError as e:
        # 某些环境（沙箱/云盘/杀软拦截）删除会经 SHFileOperationW 之类外壳接口，
        # 可能出现"文件其实已删除却仍抛错"的假失败；按结果二次校验，文件已消失视为成功。
        if not os.path.exists(path):
            _log_delete(username, base, size)
            return True, ""
        return False, f"删除失败: {e}"
    _log_delete(username, base, size)
    return True, ""


def _log_delete(username, name, size):
    """写一条「删除备份」的操作日志（审计追踪用）。

    刻意不抛异常：审计写不进去也不能让删除操作失败 —— 此时备份已经没了，
    再抛错只会让调用方误以为删除失败而重试。
    """
    try:
        _wd.log_operation(username or "系统", "删除备份",
                          "删除数据库备份文件: %s（%d 字节）" % (name, size),
                          "backups", name)
    except Exception as e:
        try:
            _wd.logger.warning("写删除备份的操作日志失败 (%s): %s", name, e)
        except Exception:
            pass
    return True, ""


def restore_database(backup_path):
    """从备份恢复：路径双校验 → 自动备份当前库 → 覆盖 → 完整性校验。

    2026-10-01 加固（P2 备份/恢复）：
      1) **路径双校验**：必须 .db 结尾，且 realpath 必须落在 BACKUP_DIR 之内
         （此前只做了 basename，调用方一旦传错目录仍可能覆盖任意路径）；
      2) 恢复前**强制自动备份**当前库（原有行为保留）；
      3) 恢复后跑 PRAGMA integrity_check，损坏则明确报错，而不是让用户以为恢复成功；
      4) 源文件先用 sqlite3 打开验证是合法库，避免拿任意文件覆盖活动库。
    """
    if not backup_path:
        return False, "备份文件不存在"
    try:
        real_src = os.path.realpath(backup_path)
        real_bak_dir = os.path.realpath(_wd.BACKUP_DIR)
    except Exception as e:
        return False, f"备份路径无效：{e}"
    if not real_src.lower().endswith(".db"):
        return False, "仅支持从 .db 备份文件恢复"
    if os.path.commonpath([real_src, real_bak_dir]) != real_bak_dir:
        return False, "备份文件必须位于备份目录内，已拒绝该路径"
    if not os.path.exists(real_src):
        return False, "备份文件不存在"

    # 先验证源文件确实是一个可用的 SQLite 数据库
    try:
        probe = sqlite3.connect(f"file:{real_src}?mode=ro", uri=True, timeout=5)
        try:
            probe.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            probe.close()
    except Exception as e:
        return False, f"备份文件不是有效的数据库文件：{e}"

    # 2026-10-01（第二批）：整段恢复放进维护模式——
    # 置位后写操作直接拒绝，并持全局写锁等在途写事务收尾，避免恢复中途被写入打断。
    with maintenance_mode("数据库恢复"):
        backup_database()      # 恢复前强制自动备份，留一条后悔路
        # B4：恢复时应用可能正写库，设置 busy_timeout 避免 "database is locked"
        src = sqlite3.connect(real_src)
        src.execute("PRAGMA busy_timeout=5000")
        dst = sqlite3.connect(_wd.DB_PATH)
        dst.execute("PRAGMA busy_timeout=5000")
        try:
            counts_before = _table_counts(dst)
            with dst:
                src.backup(dst)
            result = dst.execute("PRAGMA integrity_check").fetchone()
            if result and str(result[0]).lower() != "ok":
                _wd.logger.error("恢复后完整性检查未通过: %s", result[0])
                return False, f"恢复完成，但完整性检查未通过（{result[0]}），建议从自动备份再恢复一次"
            counts_after = _table_counts(dst)
        finally:
            dst.close()
            src.close()

    # 关键表计数比对：写进日志，同时回给调用方，让用户能立刻确认「恢复的是不是预期那份备份」
    _wd.logger.info("数据库恢复完成，关键表计数 %s -> %s", counts_before, counts_after)
    summary = "、".join(f"{t} {counts_before.get(t)}→{counts_after.get(t)}"
                       for t in _wd.KEY_TABLES if counts_before.get(t) != counts_after.get(t))
    if summary:
        return True, f"恢复成功（记录数变化：{summary}）"
    return True, "恢复成功（各表记录数与恢复前一致）"


def reset_database():
    """数据初始化：清空业务数据（保留用户）"""
    backup_database()
    conn = _wd.get_db()
    for table in ["meter_readings", "charges", "payments", "settlements", "operation_logs"]:
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    _wd._close_db(conn)
    return True


# ---- 环状导入的绑定位置（见文件头「抽取约定」第 4 条）：必须在所有定义之后 ----
from core import web_data as _wd  # noqa: E402
