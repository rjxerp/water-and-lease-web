"""系统设置与备份恢复（从 services.py 拆出，2026-11-17）。

提醒设置 / 自动备份设置 / 备份与恢复 / 初始化 / 密码哈希 / 数据库优化。

**红线**：恢复数据库必须走 `inspect_database_file` 的完整校验链，
且备份保留份数由 `BACKUP_KEEP_COUNT` 控制。
"""
import os
import sqlite3
import datetime
import shutil

from typing import List, Optional, Tuple

from db_utils import DatabaseUtils
from logger_module import log_error, log_info, log_warning, log_debug

def get_reminder_settings() -> dict:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {}
        cursor = DatabaseUtils.execute_query(conn,
            "SELECT contract_reminder_days, rent_reminder_days, screen_timeout_minutes, reminder_frequency FROM reminder_settings LIMIT 1")
        row = _rows(cursor)
        if not row:
            return {"contract_reminder_days": 30, "rent_reminder_days": 7,
                    "screen_timeout_minutes": 30, "reminder_frequency": 60}
        return {"contract_reminder_days": row[0][0] or 30, "rent_reminder_days": row[0][1] or 7,
                "screen_timeout_minutes": row[0][2] or 30, "reminder_frequency": row[0][3] or 60}
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def save_reminder_settings(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM reminder_settings LIMIT 1")
        row = cursor.fetchone()
        vals = (int(data.get("contract_reminder_days") or 30), int(data.get("rent_reminder_days") or 7),
                int(data.get("screen_timeout_minutes") or 30), int(data.get("reminder_frequency") or 60))
        if row:
            cur = DatabaseUtils.execute_query(conn,
                "UPDATE reminder_settings SET contract_reminder_days=?, rent_reminder_days=?, screen_timeout_minutes=?, reminder_frequency=? WHERE id=?",
                vals + (row[0],))
            if cur is None:
                return False, "保存提醒设置失败"
        else:
            cur = DatabaseUtils.execute_query(conn,
                "INSERT INTO reminder_settings (contract_reminder_days, rent_reminder_days, screen_timeout_minutes, reminder_frequency) VALUES (?, ?, ?, ?)",
                vals)
            if cur is None:
                return False, "保存提醒设置失败"
        conn.commit()
        _log_op(username, "系统设置", "保存提醒设置", "成功")
        return True, "提醒设置保存成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_auto_backup_settings() -> dict:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _rows
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return {}
        # 自动备份设置表不存在时自动创建（老库升级自愈）
        conn.execute('''CREATE TABLE IF NOT EXISTS auto_backup_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enabled INTEGER DEFAULT 0,
            frequency TEXT DEFAULT '每天',
            backup_time TEXT DEFAULT '00:00',
            backup_path TEXT DEFAULT ''
        )''')
        conn.commit()
        cursor = DatabaseUtils.execute_query(conn, "SELECT id, enabled, frequency, backup_time, backup_path FROM auto_backup_settings LIMIT 1")
        row = _rows(cursor)
        if not row:
            return {"enabled": False, "frequency": "每天", "backup_time": "00:00", "backup_path": ""}
        r = row[0]
        return {"enabled": bool(r[1]), "frequency": r[2] or "每天", "backup_time": r[3] or "00:00", "backup_path": r[4] or ""}
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def save_auto_backup_settings(data: dict, username: str) -> Tuple[bool, str]:
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "无法获取数据库连接"
        # 自动备份设置表不存在时自动创建（老库升级自愈）
        conn.execute('''CREATE TABLE IF NOT EXISTS auto_backup_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            enabled INTEGER DEFAULT 0,
            frequency TEXT DEFAULT '每天',
            backup_time TEXT DEFAULT '00:00',
            backup_path TEXT DEFAULT ''
        )''')
        conn.commit()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM auto_backup_settings LIMIT 1")
        row = cursor.fetchone()
        backup_path = data.get("backup_path") or ""
        if not backup_path.strip():
            # 2026-09-01 修改：路径留空则使用项目根 auto_backup/ 文件夹，不存在自动创建
            default_ab_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "auto_backup")
            try:
                os.makedirs(default_ab_dir, exist_ok=True)
            except Exception as e:
                # 目录建不出来，后续自动备份会直接失败 —— 这里必须留痕。
                log_warning(f"创建默认自动备份目录失败 {default_ab_dir}: {e}")
        vals = (1 if data.get("enabled") else 0, data.get("frequency") or "每天",
                data.get("backup_time") or "00:00", backup_path)
        if row:
            cur = DatabaseUtils.execute_query(conn, "UPDATE auto_backup_settings SET enabled=?, frequency=?, backup_time=?, backup_path=? WHERE id=?",
                vals + (row[0],))
            if cur is None:
                return False, "保存自动备份设置失败"
        else:
            cur = DatabaseUtils.execute_query(conn, "INSERT INTO auto_backup_settings (enabled, frequency, backup_time, backup_path) VALUES (?, ?, ?, ?)", vals)
            if cur is None:
                return False, "保存自动备份设置失败"
        conn.commit()
        _log_op(username, "系统设置", "保存自动备份设置", "成功")
        return True, "自动备份设置保存成功"
    except Exception as e:
        return False, f"保存失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)

def get_db_path() -> str:
    return DatabaseUtils.get_db_path()

# 备份保留份数（原先住在 services.py；此处本地定义，因函数默认参数在
# 模块加载时求值，无法用延迟 import）。services.py 会再导出本常量。
BACKUP_KEEP_COUNT = 30

def _prune_old_backups(target_dir: str, keep: int = BACKUP_KEEP_COUNT) -> int:
    """按文件名时间戳保留最新 keep 份 *_backup_*.db，返回删除数量（失败不阻塞备份）

    连带清理 SQLite WAL 附属文件：备份库是 WAL 模式，会留下同名的
    .db-shm / .db-wal。主库 .db 被删后若附属文件留着，就成了**永远不会被
    清理的孤儿**（本函数只匹配 .db，附属文件不匹配），备份目录会持续膨胀。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import BACKUP_KEEP_COUNT
    try:
        import re as _re2
        _BACKUP_RE = r".*_backup_\d{8}_\d{6}\.db$"
        all_names = os.listdir(target_dir)
        files = [f for f in all_names if _re2.match(_BACKUP_RE, f)]
        removed = 0
        if len(files) > keep:
            files.sort()  # 文件名含 YYYYMMDD_HHMMSS，字典序即时间序
            for old in files[:-keep]:
                try:
                    os.remove(os.path.join(target_dir, old))
                    removed += 1
                except OSError as e:
                    # 删不掉会导致备份目录无限膨胀（达到上限后新备份可能被跳过）。
                    log_warning(f"清理旧备份文件失败 {old}: {e}")
                    continue
                # 主库已删 —— 同名附属文件必须一起删，否则变成永远清不掉的孤儿
                for _suffix in ("-shm", "-wal"):
                    try:
                        os.remove(os.path.join(target_dir, old + _suffix))
                    except OSError:
                        pass  # 附属文件不存在 / 被占用，不影响主流程
        # 扫除孤儿附属文件：主库 .db 已不存在，附属文件却还在（历史遗留 / 上次清理遗漏）
        # 附属名形如 "X.db-shm" / "X.db-wal" → 基名 "X"（去掉 ".db-shm" / ".db-wal" 共 7 字符）
        _db_set = set(files)
        for _name in all_names:
            if not _name.endswith(("-shm", "-wal")):
                continue
            _base = _name[:-7] + ".db"          # "X.db-shm" → "X.db"
            if _base in _db_set:
                continue  # 主库还在，附属文件属于活备份，不能动
            if not _re2.match(_BACKUP_RE, _base):
                continue  # 不是备份文件（业务库等），一律不碰
            try:
                os.remove(os.path.join(target_dir, _name))
            except OSError:
                pass
        return removed
    except Exception:
        return 0

# 恢复前快照的保留份数（独立于业务备份的 BACKUP_KEEP_COUNT）
SNAPSHOT_KEEP_COUNT = 10

def _prune_old_snapshots(target_dir: str, keep: int = SNAPSHOT_KEEP_COUNT) -> int:
    """按文件名时间戳保留最新 keep 份 *_pre_restore_snapshot_*.db，返回删除数量。

    与业务备份分开计数：快照是「恢复失误的退路」，业务备份是「日常归档」，
    两者放在同一个目录（auto_backup/），共用保留名额会互相挤掉。
    附属的 -shm/-wal 一并清理，避免留下永远清不掉的孤儿文件。
    """
    try:
        import re as _re2
        _SNAP_RE = r".*_pre_restore_snapshot_\d{8}_\d{6}\.db$"
        all_names = os.listdir(target_dir)
        files = [f for f in all_names if _re2.match(_SNAP_RE, f)]
        removed = 0
        if len(files) > keep:
            files.sort()  # 文件名含时间戳，字典序即时间序
            for old in files[:-keep]:
                try:
                    os.remove(os.path.join(target_dir, old))
                    removed += 1
                except OSError as e:
                    log_warning(f"清理旧恢复前快照失败 {old}: {e}")
                    continue
                for _suffix in ("-shm", "-wal"):
                    try:
                        os.remove(os.path.join(target_dir, old + _suffix))
                    except OSError:
                        pass
        return removed
    except Exception:
        return 0

def _get_offsite_backup_dir() -> str:
    """异地备份目录：优先环境变量 LEASE_OFFSITE_BACKUP_DIR，其次 config.json app_settings.offsite_backup_dir"""
    env = (os.environ.get("LEASE_OFFSITE_BACKUP_DIR") or "").strip()
    if env:
        return env
    try:
        from config_utils import ConfigManager
        cfg = ConfigManager.load_config() or {}
        return str((cfg.get("app_settings") or {}).get("offsite_backup_dir") or "").strip()
    except Exception:
        return ""

def backup_database(target_dir: Optional[str] = None, username: str = "") -> Tuple[bool, str, str]:
    """一致性备份数据库（sqlite3.backup API）"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    try:
        db_path = DatabaseUtils.get_db_path()
        if not db_path or not os.path.exists(db_path):
            return False, "数据库文件不存在", ""
        if not target_dir:
            # 2026-09-01 修改：手动备份默认目录改为项目根 backup/（原 auto_backup/），目录不存在自动创建
            target_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backup")
        os.makedirs(target_dir, exist_ok=True)
        db_name = os.path.splitext(os.path.basename(db_path))[0]
        backup_filename = f"{db_name}_backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        backup_path = os.path.join(target_dir, backup_filename)
        src = sqlite3.connect(db_path)
        try:
            dst = sqlite3.connect(backup_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        verify_conn = sqlite3.connect(backup_path)
        try:
            integrity = verify_conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            verify_conn.close()
        if integrity != "ok":
            return False, f"备份文件完整性校验失败: {integrity}", ""
        # 保留策略（P1-8）：只保留最新 BACKUP_KEEP_COUNT 份，防止备份无限增长
        _prune_old_backups(target_dir)
        # 异地备份（P1-8）：配置了 offsite_backup_dir 时拷贝一份，失败仅告警不阻塞
        offsite_dir = _get_offsite_backup_dir()
        if offsite_dir:
            try:
                os.makedirs(offsite_dir, exist_ok=True)
                offsite_path = os.path.join(offsite_dir, backup_filename)
                shutil.copy2(backup_path, offsite_path)
                _prune_old_backups(offsite_dir)
                _log_op(username, "系统设置", "异地备份", "成功", f"异地副本: {offsite_path}")
            except Exception as off_err:
                _log_op(username, "系统设置", "异地备份", "失败", f"拷贝到 {offsite_dir} 失败: {off_err}")
        if username:
            _log_op(username, "系统设置", "备份数据", "成功", f"备份文件: {backup_path}")
        return True, "数据备份成功（含最新数据）", backup_path
    except Exception as e:
        return False, f"数据备份失败: {str(e)}", ""

def _auto_backup_dir(db_path: str) -> str:
    """自动备份目录：优先用 auto_backup_settings 里配置的 backup_path，否则用项目根 auto_backup/。

    与 svc_auto_backup 的自动备份落盘口径保持一致（同一份设置、同一处解析）。
    这里只 SELECT、不建表 —— 恢复过程中绝不能因为读设置而改动线上库。
    """
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            row = conn.execute(
                "SELECT backup_path FROM auto_backup_settings LIMIT 1").fetchone()
            target = (row[0] or "").strip() if row else ""
        finally:
            conn.close()
        if target:
            return target
    except Exception as e:
        log_warning(f"读取自动备份目录设置失败，回落到默认 auto_backup 目录: {e}")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "auto_backup")

def _table_digest(conn) -> dict:
    """各业务表的内容摘要（逐行 sha256）。

    比"行数"强得多：行数相同的两个库，内容仍可能完全不同
    （改了一行的值，行数不变）。摘要相等才谈得上"内容与恢复前一致"。
    """
    import hashlib
    digests = {}
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for name in sorted(names):
        h = hashlib.sha256()
        h.update(name.encode("utf-8"))
        for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid'):
            h.update(repr(row).encode("utf-8"))
        digests[name] = h.hexdigest()
    return digests

def _create_pre_restore_snapshot(db_path: str) -> Tuple[bool, str, str]:
    """恢复前给「当前库」拍一份快照，作为恢复错了时的退路。

    返回 (成功?, 快照路径, 失败原因)。

    为什么必须有：恢复是用旧备份覆盖现库，**不可逆** —— 备份选错一份，
    现库数据就永久没了。快照必须与恢复前的库内容一致，否则退路本身就是坏的。

    实现要点：
      1. 用 sqlite3 的 backup API 复制（能把 WAL 里已提交的事务一并带上，
         直接 copy 文件会丢 WAL 内容）；
      2. 全程在同一个读事务里取内容摘要 —— 行数与快照出自同一时点，
         不会与并发写入互相打架；
      3. 落盘后做 integrity_check，并逐表比对内容摘要。
    """
    try:
        if not db_path or not os.path.exists(db_path):
            return False, "", f"当前数据库文件不存在: {db_path}"
        target_dir = _auto_backup_dir(db_path)
        os.makedirs(target_dir, exist_ok=True)
        db_name = os.path.splitext(os.path.basename(db_path))[0]
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        # 命名刻意**不**含 "_backup_" —— 业务备份的保留策略按 "*_backup_<时间戳>.db"
        # 匹配清理并保留最新 BACKUP_KEEP_COUNT 份；快照若共用这个命名，
        # 会跟真实业务备份抢保留名额（极端情况下把业务备份删掉）。
        # 快照用独立命名 + 独立保留策略。
        snap_path = os.path.join(target_dir, f"{db_name}_pre_restore_snapshot_{stamp}.db")
        src = sqlite3.connect(db_path, timeout=15)
        try:
            # 固定读视图：摘要与快照出自同一时点，避免与并发写入互相打架
            src.isolation_level = None
            src.execute("BEGIN")
            before = _table_digest(src)
            dst = sqlite3.connect(snap_path, timeout=15)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            try:
                src.rollback()
            except Exception:
                pass
            src.close()
        # 校验：快照本身完整 + 与恢复前的库内容逐表一致
        check = sqlite3.connect(snap_path, timeout=15)
        try:
            integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                return False, snap_path, f"恢复前快照完整性校验失败: {integrity}"
            after = _table_digest(check)
        finally:
            check.close()
        if before != after:
            return False, snap_path, "恢复前快照内容与当前库不一致"
        # 快照按**独立**保留份数清理（不与业务备份共用名额，见上面的命名说明）
        _prune_old_snapshots(target_dir)
        return True, snap_path, ""
    except Exception as e:
        return False, "", f"恢复前快照失败: {e}"

def _write_db_content(src_path: str, db_path: str) -> None:
    """把 src_path 的**内容**写进 db_path（src=备份/快照, dst=现库）。

    为什么不能用 shutil.copy2 覆盖主库文件（2026-11-20 实测踩坑）：
      1. copy2 只换主库文件，**换不掉同名 -wal/-shm**；
      2. 旧 -wal 里已提交的事务帧，会在下次打开时被 SQLite **应用回新库**
         —— 实测「旧数据复活」（restore 看着成功，库里却是恢复前的旧数据）；
      3. Windows 上 -wal 常被其它连接占着，删不掉；copy2 之后旧 WAL 还在，
         恢复结果就是「假成功 + 假数据」。

    SQLite 自己的 backup API 由 SQLite 接管目标库的页与 WAL 状态：
    逐页覆盖 + 目标库截断到源大小，写完即自洽，**不依赖删 sidecar 成功**。
    """
    src = sqlite3.connect(src_path, timeout=15)
    dst = sqlite3.connect(db_path, timeout=15)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    # 把 WAL 里的内容落回主库，避免下次读到半截状态（失败不致命：内容已写入）
    try:
        ck = sqlite3.connect(db_path, timeout=15)
        try:
            ck.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            ck.close()
    except Exception as e:
        log_warning(f"恢复后 WAL 落盘失败（内容已写入，继续）: {e}")


def _db_digest(path: str) -> dict:
    """对库文件取各业务表的内容摘要（用于校验恢复结果）。"""
    conn = sqlite3.connect(path, timeout=15)
    try:
        return _table_digest(conn)
    finally:
        conn.close()


def _rollback_from_snapshot(db_path: str, snap_path: str) -> bool:
    """覆盖失败时用恢复前快照把现库拉回来（当前库不被写坏）。

    同样走 backup API —— 用 copy2 覆盖的话，残留的旧 -wal 会把旧数据
    又「复活」一遍，等于没回滚。
    """
    if not snap_path or not os.path.exists(snap_path):
        return False
    try:
        _write_db_content(snap_path, db_path)
        return True
    except Exception as e:
        log_error(f"用恢复前快照回滚数据库失败: {e}")
        return False

def _stage_backup(backup_path: str, db_path: str) -> Tuple[bool, str]:
    """把备份文件先落到 db_path 旁边的临时文件并复校。

    返回 (成功?, 临时文件路径)。这一步完全不动现库 —— 备份文件有问题
    （截断/损坏/复制中断）时，现库仍是原样。

    用 backup API 而不是 copy2：备份库可能是 WAL 模式且 -wal 里还有
    已提交事务，copy2 只搬主库文件会漏掉那部分数据；backup API 会把
    WAL 内容一并折进临时库，临时库自身是完整自洽的。
    """
    tmp_path = db_path + ".restore_tmp"
    src = sqlite3.connect(backup_path, timeout=15)
    try:
        dst = sqlite3.connect(tmp_path, timeout=15)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    conn = sqlite3.connect(tmp_path, timeout=15)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()
    if integrity != "ok":
        raise ValueError(f"备份文件校验未通过（integrity={integrity}）")
    return True, tmp_path

def restore_database(backup_path: str, username: str) -> Tuple[bool, str]:
    """从备份文件恢复（覆盖当前库）

    安全顺序（2026-11-20 加固）：
      1. 校验备份文件本身完整；
      2. **恢复前先给当前库拍快照**（auto_backup/）—— 备份选错时能退回去；
         快照拍不出来就直接中止恢复，绝不拿现库去赌；
      3. 备份先落到临时文件并复校，再覆盖现库 —— 复制中断/校验不过时，
         当前库保持原样，不会被写坏；真覆盖到一半失败，用快照回滚。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    try:
        if not backup_path or not os.path.exists(backup_path):
            return False, "备份文件不存在"
        check_conn = sqlite3.connect(backup_path)
        try:
            integrity = check_conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            check_conn.close()
        if integrity != "ok":
            return False, f"备份文件不完整（integrity={integrity}），拒绝恢复！"
        db_path = DatabaseUtils.get_db_path()
        # ① 恢复前快照（退路）：拍不出来 → 中止恢复，现库一律不动
        ok_snap, snap_path, snap_msg = _create_pre_restore_snapshot(db_path)
        if not ok_snap:
            log_error(f"恢复中止：恢复前快照不可用: {snap_msg}")
            return False, f"恢复已中止：{snap_msg}（当前数据未被改动）"
        log_info(f"恢复前快照已生成: {snap_path}")
        # ② 备份先落临时文件并复校 —— 这一段完全不动现库
        tmp_path = db_path + ".restore_tmp"
        try:
            _stage_backup(backup_path, db_path)
        except Exception as e:
            log_error(f"恢复中止：备份文件不可用: {e}")
            return False, f"恢复已中止：{e}（当前数据未被改动）"
        # 校验基准：备份内容摘要（临时库 = 备份的完整内容）
        try:
            want = _db_digest(tmp_path)
        except Exception as e:
            log_error(f"恢复中止：无法读取备份内容摘要: {e}")
            return False, f"恢复已中止：无法读取备份内容摘要（当前数据未被改动）"
        # ③ 覆盖现库
        try:
            DatabaseUtils.set_db_path(db_path)  # 重置连接池，释放旧句柄
            DatabaseUtils._money_migrated = None
            # 用 SQLite backup API 把备份内容写进现库：
            # 不能用 shutil.copy2 覆盖主库文件 —— 旧 -wal 残留会被 SQLite
            # 应用回新库，导致「旧数据复活」（实测复现，见 _write_db_content 注释）。
            _write_db_content(tmp_path, db_path)
        except Exception as e:
            # 覆盖到一半失败 → 用恢复前快照把现库拉回来
            log_error(f"恢复失败，正在用恢复前快照回滚: {e}")
            _rollback_from_snapshot(db_path, snap_path)
            return False, f"数据恢复失败（已回滚到恢复前状态）: {str(e)}"
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        DatabaseUtils.set_db_path(db_path)  # 换库后重置连接池，避免复用旧句柄
        DatabaseUtils._money_migrated = None
        # ④ 恢复后校验：现库内容必须与备份一致，不一致说明恢复没生效
        #    （例如旧 -wal 残留把旧数据又写了回来）→ 回滚，不留半吊子状态。
        try:
            got = _db_digest(db_path)
        except Exception as e:
            log_error(f"恢复后校验失败（无法读取现库）: {e}")
            _rollback_from_snapshot(db_path, snap_path)
            return False, "数据恢复失败（已回滚到恢复前状态）: 恢复后无法校验数据库"
        if got != want:
            log_error("恢复后内容校验不一致（现库内容与备份不符），正在回滚")
            _rollback_from_snapshot(db_path, snap_path)
            return False, "数据恢复失败（已回滚到恢复前状态）: 恢复后内容校验不一致"
        _log_op(username, "系统设置", "恢复数据", "成功",
                f"恢复来源: {backup_path}; 恢复前快照: {snap_path}")
        return True, "数据恢复成功，请刷新页面加载新数据"
    except Exception as e:
        return False, f"数据恢复失败: {str(e)}"

def initialize_database(username: str, tables: Optional[List[str]] = None) -> Tuple[bool, str]:
    """数据初始化

    对齐原版 ui_system_settings_tab.initData：
    - 传入 tables 时：仅清空所选表 + 重建默认 admin（初始密码 admin）与 reminder_settings(30/7)
    - 未传 tables 时：沿用 force_initialize_database 全量重建（兼容旧行为）

    F-03（2026-09-17 交付整改）：初始化不可逆，执行前先自动做一次一致性备份；
    备份失败则中止初始化（宁可不做，不可无退路）。
    """
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    try:
        ok_bk, msg_bk, _path = backup_database(username=username)
        if not ok_bk:
            return False, f"初始化中止：自动备份失败（{msg_bk}），请先排查备份能力再初始化"
        _log_op(username, "系统设置", "数据初始化", "成功", f"初始化前自动备份: {_path}")
        if tables:
            allowed = {"contracts", "rent_records", "users", "houses", "landlords",
                       "tenants", "notes", "operation_logs", "utility_fee"}
            sel = [t for t in tables if t in allowed]
            if not sel:
                return False, "未选择有效的初始化表"
            conn = None
            try:
                conn = DatabaseUtils.get_connection()
                if not conn:
                    return False, "无法获取数据库连接"
                cursor = conn.cursor()
                # 连接默认开启外键约束（get_connection 执行 PRAGMA foreign_keys=ON），
                # 逐表 DELETE 会被外键拦截（如 rent_records.contract_no 引用 contracts.contract_no）。
                # 故先临时关闭外键再清表，完成后恢复；PRAGMA 须在事务外执行（首条 DML 前）。
                cursor.execute("PRAGMA foreign_keys=OFF")
                try:
                    results = []
                    for t in sel:
                        cursor.execute(f"DELETE FROM {t}")
                        results.append(f"已清空表: {t}")
                    # 重建默认数据（对齐原版：提醒设置 + 管理员初始密码 admin）
                    if "reminder_settings" in sel:
                        cursor.execute("SELECT COUNT(*) FROM reminder_settings")
                        if cursor.fetchone()[0] == 0:
                            cursor.execute("INSERT INTO reminder_settings (contract_reminder_days, rent_reminder_days) VALUES (?, ?)", (30, 7))
                            results.append("已插入默认提醒设置")
                    if "users" in sel:
                        cursor.execute("SELECT COUNT(*) FROM users WHERE username = ?", ("admin",))
                        if cursor.fetchone()[0] == 0:
                            default_hash = auth_hash_password("admin")
                            cursor.execute("INSERT INTO users (username, password, role) VALUES (?, ?, ?)", ("admin", default_hash, "管理员"))
                            results.append("已插入默认管理员用户（初始密码 admin）")
                    conn.commit()
                    _log_op(username, "系统设置", "数据初始化", "成功", "; ".join(results))
                    return True, "数据初始化完成：" + "；".join(results)
                finally:
                    # 无论成功失败都恢复外键约束（连接回池前必须恢复）
                    try:
                        cursor.execute("PRAGMA foreign_keys=ON")
                    except Exception as e:
                        # 连接回池前没恢复外键，会让后续请求的外键约束静默失效 —— 必须留痕。
                        log_warning(f"数据初始化后恢复 PRAGMA foreign_keys 失败: {e}")
            finally:
                if conn:
                    DatabaseUtils.close_connection(conn)
        ok, results = DatabaseUtils.force_initialize_database()
        _log_op(username, "系统设置", "数据初始化", "成功" if ok else "失败")
        if ok:
            return True, "数据初始化完成"
        return False, "数据初始化失败: " + "；".join(str(r) for r in results[-5:])
    except Exception as e:
        return False, f"数据初始化失败: {str(e)}"

def auth_hash_password(password: str) -> str:
    """生成 PBKDF2 密码哈希（与 auth.PasswordUtils 一致，避免循环导入）"""
    import hashlib, base64, os as _os
    salt = _os.urandom(16)
    dk = hashlib.pbkdf2_hmac('sha256', str(password).encode('utf-8'), salt, 210000)
    return (f"pbkdf2$210000$"
            f"{base64.b64encode(salt).decode('ascii')}$"
            f"{base64.b64encode(dk).decode('ascii')}")

def optimize_database(username: str) -> Tuple[bool, str]:
    """数据库优化（VACUUM + 重建索引）"""
    # 延迟导入：避免与 services 的循环依赖（services 又再导出本模块）。
    from services import _log_op
    try:
        from database_optimization.core import DatabaseOptimizer
        from database_optimization.config import OptimizerConfig
        cfg = OptimizerConfig.get_default_config()
        optimizer = DatabaseOptimizer(cfg)
        result = optimizer.optimize()
        ok = result.success
        _log_op(username, "系统设置", "数据库优化", "成功" if ok else "失败",
                f"耗时: {result.get_duration():.1f}s")
        if ok:
            return True, f"数据库优化完成（耗时 {result.get_duration():.1f} 秒）"
        return False, "数据库优化失败"
    except Exception as e:
        return False, f"数据库优化失败: {str(e)}"
