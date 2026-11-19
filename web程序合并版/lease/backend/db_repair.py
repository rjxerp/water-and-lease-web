"""库状态三态判定与修复熔断（从 db_utils.py 拆出，2026-11-17）。

本模块提供 `RepairMixin`，由 `db_utils.py` 的 `DatabaseUtils` 继承。

**背景（2026-10-01 第三批 P0 修复）**：原实现用 `except Exception` 兜底，
把「打不开库」（权限/占用/路径不可达）与「内容真坏了」混为一谈，
导致每次重连都复制一份备份（实测 40 秒几十份），甚至走 force_initialize_database
把暂时打不开的正式库删掉 —— 存在真实数据丢失风险。

**三态**：
  - DB_STATE_OK          可正常打开（含文件不存在待新建）
  - DB_STATE_CORRUPTED   内容确实坏了 → 允许修复、允许重建
  - DB_STATE_INACCESSIBLE 暂时打不开 → **绝不修复、绝不重建、绝不碰文件**

误判方向落在安全侧：宁可「打不开就一直打不开」，也不能把好库当坏库处理。

**红线**：认不出的异常一律归「不可达」，绝不判损坏。
类级可变状态（`_repair_attempted`/`_repair_lock`/`_inaccessible_warned`）
留在 db_utils.py，本模块通过 `self.` 访问。
"""

import shutil

import os
import sqlite3
import time
import traceback

from logger_module import (log_debug, log_error, log_info, log_warning)


class RepairMixin:
    """本 mixin 的方法体自 db_utils.py 原样搬运，未改逻辑。

    由 DatabaseUtils 继承后，调用路径与拆分前完全一致。
"""

    @staticmethod
    def _classify_sqlite_error(exc, db_path=""):
        """把打开/检查数据库时的异常分类为 DB_STATE_CORRUPTED 或 DB_STATE_INACCESSIBLE。

        只有**明确指向「文件内容不是合法数据库」**的异常才归为损坏；
        其余一律归为暂时不可达（安全侧）。

        Args:
            exc: sqlite3 抛出的异常
            db_path (str): 库路径，仅用于日志

        Returns:
            str: DB_STATE_CORRUPTED 或 DB_STATE_INACCESSIBLE
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        msg = str(exc).lower()

        # 明确「内容坏了」的特征
        corrupted_markers = (
            "file is not a database",
            "not a database",
            "file is encrypted or is not a database",
            "malformed",
            "corrupt",
        )
        if any(m in msg for m in corrupted_markers):
            return DatabaseUtils.DB_STATE_CORRUPTED

        # 明确「暂时打不开」的特征（权限 / 占用 / IO / 路径）
        inaccessible_markers = (
            "unable to open database file",
            "unable to open",
            "permission",
            "access is denied",
            "readonly",
            "read-only",
            "database is locked",
            "table is locked",
            "disk i/o error",
            "out of memory",
            "no such file",
            "cannot open",
            "is being used by another process",
        )
        if any(m in msg for m in inaccessible_markers):
            return DatabaseUtils.DB_STATE_INACCESSIBLE

        # 认不出来的异常按「不可达」处理（安全侧）：不修复、不重建、不动文件。
        return DatabaseUtils.DB_STATE_INACCESSIBLE

    @staticmethod
    def _probe_database_state(db_path):
        """实际探测数据库状态（无缓存）。

        Returns:
            str: DB_STATE_OK / DB_STATE_CORRUPTED / DB_STATE_INACCESSIBLE
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        if not db_path or not os.path.exists(db_path):
            # 文件不存在不是"损坏"，是"需要新建"（由 get_connection 负责创建）
            return DatabaseUtils.DB_STATE_OK

        # 文件大小为 0：等价于"不是合法数据库"，判为损坏（可修复/可重建）
        try:
            if os.path.getsize(db_path) == 0:
                log_error(f"_probe_database_state: 数据库文件为空（0 字节）: {db_path}")
                return DatabaseUtils.DB_STATE_CORRUPTED
        except OSError as size_error:
            log_warning(
                f"_probe_database_state: 读取数据库文件大小失败，视为不可达: {size_error}")
            return DatabaseUtils.DB_STATE_INACCESSIBLE

        test_conn = None
        try:
            test_conn = sqlite3.connect(db_path, timeout=5)
            cursor = test_conn.cursor()

            cursor.execute("PRAGMA integrity_check")
            result = cursor.fetchone()[0]
            if result != "ok":
                log_error(f"_probe_database_state: 完整性检查失败，判定为损坏: {result}")
                return DatabaseUtils.DB_STATE_CORRUPTED

            cursor.execute("SELECT count(*) FROM sqlite_master")
            cursor.fetchone()
            return DatabaseUtils.DB_STATE_OK

        except sqlite3.Error as e:
            state = DatabaseUtils._classify_sqlite_error(e, db_path)
            if state == DatabaseUtils.DB_STATE_CORRUPTED:
                log_error(f"_probe_database_state: 数据库文件已损坏: {e}")
            else:
                # 关键：这里绝不能判成损坏，否则会触发"复制备份 + VACUUM"风暴
                log_warning(
                    f"_probe_database_state: 数据库当前无法打开（非损坏，跳过修复）: {e}")
            return state
        except Exception as e:
            log_warning(
                f"_probe_database_state: 探测数据库状态时出现未预期错误，视为不可达: {e}")
            return DatabaseUtils.DB_STATE_INACCESSIBLE
        finally:
            if test_conn is not None:
                try:
                    test_conn.close()
                except Exception as close_err:
                    log_debug(f"关闭完整性检查连接时出错: {close_err}")

    @staticmethod
    def _get_database_state(db_path):
        """带 60 秒 TTL 缓存的库状态探测。

        缓存复用 _integrity_check_cache（db_path → (timestamp, state)）。
        注意：缓存值已由 bool 改为三态字符串。60 秒 TTL 同时起到
        「同一库短时间内不反复探测」的限流作用。

        Returns:
            str: DB_STATE_OK / DB_STATE_CORRUPTED / DB_STATE_INACCESSIBLE
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        if not db_path or not os.path.exists(db_path):
            return DatabaseUtils.DB_STATE_OK

        now = time.time()
        cached = DatabaseUtils._integrity_check_cache.get(db_path)
        if cached and isinstance(cached[1], str) and (now - cached[0]) < 60:
            return cached[1]

        state = DatabaseUtils._probe_database_state(db_path)
        DatabaseUtils._integrity_check_cache[db_path] = (now, state)
        return state

    @staticmethod
    def _is_database_corrupted(db_path):
        """兼容旧接口：**仅当确认「内容损坏」**时返回 True。

        红线：旧实现把"打不开"也判成 True（`except Exception: return True`），
        这是本次修复要根除的行为 —— 它会让权限/占用问题触发备份复制风暴。
        权限/占用现在返回 False（状态为 inaccessible），不再进入修复流程。

        Args:
            db_path (str): 数据库文件路径

        Returns:
            bool: 确认损坏返回 True，其余（含不可达）返回 False
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        return DatabaseUtils._get_database_state(db_path) == DatabaseUtils.DB_STATE_CORRUPTED

    @staticmethod
    def _do_check_database_corrupted(db_path):
        """兼容旧接口：实际的完整性检查（无缓存），返回 bool。"""
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        return (DatabaseUtils._probe_database_state(db_path)
                == DatabaseUtils.DB_STATE_CORRUPTED)

    @staticmethod
    def _unique_backup_path(db_path):
        """生成不冲突的备份文件名：{db}.backup_{时间戳}[_{序号}]"""
        base = f"{db_path}.backup_{int(time.time())}"
        candidate = base
        suffix = 0
        while os.path.exists(candidate):
            suffix += 1
            candidate = f"{base}_{suffix}"
        return candidate

    @staticmethod
    def _claim_repair_slot(db_path):
        """申请一次修复额度（进程内熔断）。

        与「状态判定」互补：状态判定防的是"把好库当坏库"，
        熔断防的是"坏库反复修" —— 两者都必须有。

        Returns:
            bool: 拿到额度返回 True；本进程已用满该库的额度返回 False
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        with DatabaseUtils._repair_lock:
            used = DatabaseUtils._repair_attempted.get(db_path, 0)
            if used >= DatabaseUtils.MAX_REPAIR_ATTEMPTS_PER_PROCESS:
                return False
            DatabaseUtils._repair_attempted[db_path] = used + 1
            return True

    @staticmethod
    def _reset_repair_circuit(db_path=None):
        """重置修复熔断（显式修复成功 / 数据初始化后调用）。"""
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        with DatabaseUtils._repair_lock:
            if db_path:
                DatabaseUtils._repair_attempted.pop(db_path, None)
            else:
                DatabaseUtils._repair_attempted.clear()

    @staticmethod
    def _attempt_database_repair(db_path):
        """
        尝试修复损坏的数据库
        
        Args:
            db_path (str): 数据库文件路径
            
        Returns:
            bool: 修复是否成功
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        log_info(f"_attempt_database_repair: 开始尝试修复数据库: {db_path}")

        # 硬闸门（2026-10-01 第三批 P0）：只有"确认内容损坏"才允许修复。
        # 修复会 shutil.copy2 出一份备份，且会 VACUUM 整个库 ——
        # 对"权限不足 / 被占用"这类暂时不可达的库执行修复毫无意义，
        # 只会源源不断地堆备份副本（实测曾产生 300 份 / 77MB）。
        state = DatabaseUtils._probe_database_state(db_path)
        if state != DatabaseUtils.DB_STATE_CORRUPTED:
            log_warning(
                f"_attempt_database_repair: 库当前状态为 {state}，"
                f"并非确认损坏，拒绝修复（避免产生备份副本）: {db_path}")
            return False

        # 备份原始数据库（唯一化文件名，避免同一秒内多次备份互相覆盖）
        backup_path = DatabaseUtils._unique_backup_path(db_path)
        try:
            shutil.copy2(db_path, backup_path)
            log_info(f"_attempt_database_repair: 创建数据库备份: {backup_path}")
        except Exception as backup_error:
            log_error(f"_attempt_database_repair: 创建备份失败: {str(backup_error)}")
            # 备份失败仍继续尝试修复
        
        # 尝试使用SQLite的修复命令
        try:
            repair_conn = sqlite3.connect(db_path, timeout=10)
            cursor = repair_conn.cursor()
            
            # 执行修复命令
            cursor.execute("PRAGMA writable_schema=ON")
            
            # 尝试重建数据库
            # 注意：这是一个基本的修复方法，对于严重损坏可能不起作用
            log_info("_attempt_database_repair: 执行数据库修复命令")
            
            # 执行VACUUM命令重建数据库
            repair_conn.execute("VACUUM")
            
            # 重置writable_schema
            cursor.execute("PRAGMA writable_schema=OFF")
            
            # 检查修复后的数据库
            cursor.execute("PRAGMA integrity_check")
            result = cursor.fetchone()[0]
            
            repair_conn.close()
            
            if result == 'ok':
                log_info("_attempt_database_repair: 数据库修复成功")
                return True
            else:
                log_error(f"_attempt_database_repair: 修复后数据库仍有问题: {result}")
                return False
                
        except Exception as repair_error:
            log_error(f"_attempt_database_repair: 修复数据库时出错: {str(repair_error)}")
            try:
                if 'repair_conn' in locals():
                    repair_conn.close()
            except Exception as close_err:
                log_debug(f"关闭修复连接时出错: {close_err}")
            return False
