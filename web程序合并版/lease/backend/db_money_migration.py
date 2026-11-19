"""金额迁移标记管理（从 db_utils.py 拆出，2026-11-17）。

本模块提供 `MoneyMigrationMixin`，由 `db_utils.py` 的 `DatabaseUtils` 继承。

**职责**：判定当前库是否已完成「元 → 分」迁移。标记随「所属库路径」绑定，
切换数据库后自动失效，无需各调用方手工重置。

**红线**：
  - `_money_migrated` / `_money_migrated_path` 是**类级可变状态**，
    被外部直接访问（17 + 8 处），**必须留在 db_utils.py**，本模块用 `self.` 访问；
  - 本模块**不得** import db_utils（会成循环依赖）；
  - 方法体**原样搬运**，不改逻辑。
"""

from db_money_layer import (_fast_db_path)

import os
import sqlite3
import time
import traceback

from logger_module import (log_debug, log_error, log_info, log_warning)


class MoneyMigrationMixin:
    """本 mixin 的方法体自 db_utils.py 原样搬运，未改逻辑。

    由 DatabaseUtils 继承后，调用路径与拆分前完全一致。
"""

    @staticmethod
    def _read_migrated_flag(conn):
        """从给定连接读取迁移标记。返回 True/False，无法判定时返回 None"""
        try:
            row = conn.execute(
                "SELECT value FROM schema_meta WHERE key='amount_cents_migrated'"
            ).fetchone()
            return bool(row and str(row[0]) == '1')
        except sqlite3.OperationalError as e:
            if 'no such table' in str(e).lower():
                return False  # 确无 schema_meta：老库，未迁移
            return None        # locked / busy：无法判定
        except Exception:
            return None

    @staticmethod
    def _probe_money_migrated(db_path, conn=None):
        """实际探测库是否已完成金额迁移（存整数分）。

        返回 (结果, 是否可缓存)：
        - schema_meta 表不存在  → (False, True)  确属未迁移，可安全缓存
        - 库文件不存在          → (False, True)
        - 库被锁 / IO 等瞬时错  → (False, False) 不缓存，下次请求重新探测
          （历史实现在此静默吞异常并永久缓存 False，是金额被放大 100 倍的直接成因）

        优先用传入连接探测——连接池可能复用旧库连接，按配置路径探测会判错库。
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        if conn is not None:
            flag = DatabaseUtils._read_migrated_flag(conn)
            if flag is not None:
                return flag, True
        if not db_path or not os.path.exists(db_path):
            log_warning(f"_probe_money_migrated: 数据库文件不存在，按未迁移处理: {db_path}")
            return False, True
        last_err = None
        for attempt in range(3):
            check_conn = None
            try:
                check_conn = sqlite3.connect(db_path, timeout=5)
                flag = DatabaseUtils._read_migrated_flag(check_conn)
                if flag is not None:
                    return flag, True
                last_err = 'schema_meta 读取被阻塞'
            except sqlite3.DatabaseError as e:
                last_err = e
            except Exception as e:
                last_err = e
            finally:
                if check_conn is not None:
                    try:
                        check_conn.close()
                    except Exception as e:
                        log_debug(f"关闭探测连接失败（不影响探测结果）: {e}")
            if attempt < 2:
                time.sleep(0.2 * (attempt + 1))
        log_error(f"_probe_money_migrated: 探测失败，本次按未迁移处理且不缓存: {last_err}")
        return False, False

    @staticmethod
    def _check_money_migrated(conn=None):
        """检查数据库是否已完成金额迁移（存整数分）

        通过 schema_meta 表中的 amount_cents_migrated 标记判断，
        按当前配置库路径查询（不依赖传入连接，避免连接池复用旧库连接导致误判）。

        缓存与库路径绑定：路径变化自动重新探测，不再依赖调用方手工置 None。
        探测遇到瞬时错误时不缓存，避免一次抖动导致全进程长期错判。
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        try:
            db_path = _fast_db_path()
        except Exception:
            db_path = None
        if (DatabaseUtils._money_migrated is not None
                and DatabaseUtils._money_migrated_path == db_path):
            return DatabaseUtils._money_migrated
        migrated, cacheable = DatabaseUtils._probe_money_migrated(db_path, conn)
        if cacheable:
            DatabaseUtils._money_migrated = migrated
            DatabaseUtils._money_migrated_path = db_path
        else:
            # 不可缓存：清空缓存迫使下次重新探测
            DatabaseUtils._money_migrated = None
            DatabaseUtils._money_migrated_path = None
        return migrated

    @staticmethod
    def refresh_money_migrated():
        """强制刷新金额迁移标记缓存（切换/还原数据库后调用）"""
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        DatabaseUtils._money_migrated = None
        DatabaseUtils._money_migrated_path = None
        return DatabaseUtils._check_money_migrated()
