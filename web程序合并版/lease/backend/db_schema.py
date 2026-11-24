"""数据库结构管理（从 db_utils.py 拆出，2026-11-17）。

本模块提供 `SchemaMixin`，由 `db_utils.py` 的 `DatabaseUtils` 继承。

**职责**：建表模板缺列幂等补齐、索引补齐、关键表完整性校验、
操作日志表存在性保证。

**红线**：
  - 类级可变状态（各 cache、`_db_path`、`_conn_db_paths`）**一律留在 db_utils.py**，
    它们被外部直接访问，搬走会破坏调用路径；本模块通过 `self.` 访问；
  - 本模块**不得** import db_utils（会成循环依赖）；
  - 方法体**原样搬运**，不改逻辑 —— 本次只做位置变更。
"""

import time

from logger_module import (log_debug, log_error, log_info, log_warning)


class SchemaMixin:
    """本 mixin 的方法体自 db_utils.py 原样搬运，未改逻辑。

    由 DatabaseUtils 继承后，调用路径与拆分前完全一致。
"""

    @staticmethod
    def ensure_schema_columns(conn, db_path: str) -> int:
        """幂等补齐历史缺列：老库/恢复的旧备份若缺桌面版后期加的列，按清单 ALTER TABLE ADD COLUMN。

        Returns:
            int: 本次实际补上的列数（已齐则返回 0）
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        if not db_path or not conn:
            return 0
        now = time.time()
        cached = DatabaseUtils._ensure_schema_cache.get(db_path)
        if cached and (now - cached) < 60:
            return 0
        added = 0
        try:
            existing_tables = {
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            for table, column, col_type, default in DatabaseUtils.SCHEMA_MISSING_COLUMNS:
                if table not in existing_tables:
                    continue
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if column in cols:
                    continue
                ddl = f"ALTER TABLE {table} ADD COLUMN {column} {col_type}"
                if default is not None:
                    ddl += f" DEFAULT {default}"
                conn.execute(ddl)
                added += 1
                log_info(f"ensure_schema_columns: {table} 补齐缺失列 {column} {col_type}"
                         + (f" DEFAULT {default}" if default else ""))
            if added:
                conn.commit()
                log_info(f"ensure_schema_columns: 共补齐 {added} 个历史缺失列")
        except Exception as e:
            log_warning(f"ensure_schema_columns: 补列失败（不影响本次连接使用）: {str(e)}")
        finally:
            DatabaseUtils._ensure_schema_cache[db_path] = now
        return added

    @staticmethod
    def ensure_indexes(conn):
        """为常用查询字段补齐索引（幂等，老库升级时自动生效）

        说明：正式库在早期版本创建时没有索引，此处按需补齐。
        使用 CREATE INDEX IF NOT EXISTS，已存在时跳过，可安全重复执行。

        性能优化（2026-09-02）：原实现每次新建连接都执行 11 次
        sqlite_master 查询 + 11 次 CREATE INDEX IF NOT EXISTS。
        索引补齐是幂等操作且运行期表结构不变，按 db_path 缓存 60 秒。

        Args:
            conn: 数据库连接对象
        """
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        try:
            # 60 秒 TTL 缓存：同一库路径 60 秒内只做一次索引检查
            db_path = DatabaseUtils._conn_db_paths.get(id(conn)) or DatabaseUtils._db_path
            if db_path:
                now = time.time()
                last = DatabaseUtils._ensure_indexes_cache.get(db_path, 0)
                if now - last < 60:
                    return
            cursor = conn.cursor()
            index_operations = [
                ('rent_records', 'idx_rent_records_contract_no', 'contract_no'),
                ('rent_records', 'idx_rent_records_receipt_date', 'receipt_date'),
                ('rent_records', 'idx_rent_records_period_end', 'period_end'),
                ('contracts', 'idx_contracts_contract_no', 'contract_no'),
                ('contracts', 'idx_contracts_house_no', 'house_no'),
                ('contracts', 'idx_contracts_start_date', 'start_date'),
                ('contracts', 'idx_contracts_end_date', 'end_date'),
                # 状态自动推进按 status + end_date 扫描，status 单列索引可显著缩小扫描范围
                ('contracts', 'idx_contracts_status', 'status'),
                ('houses', 'idx_houses_house_no', 'house_no'),
                ('tenants', 'idx_tenants_tenant_name', 'tenant_name'),
                ('operation_logs', 'idx_operation_logs_log_time', 'log_time'),
                ('operation_logs', 'idx_operation_logs_username', 'username')
            ]
            created = 0
            for table_name, index_name, column_name in index_operations:
                try:
                    # 表存在时才创建
                    cursor.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                        (table_name,)
                    )
                    if cursor.fetchone():
                        cursor.execute(
                            f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name}({column_name})"
                        )
                        created += 1
                except Exception as e:
                    log_warning(f"ensure_indexes: 创建索引 {index_name} 失败: {str(e)}")
            if created:
                conn.commit()
                log_info(f"ensure_indexes: 已补齐 {created} 个索引")
            # 检查完成（无论是否创建）记录缓存时间戳
            if db_path:
                DatabaseUtils._ensure_indexes_cache[db_path] = time.time()
        except Exception as e:
            log_error(f"ensure_indexes: 补齐索引失败: {str(e)}")

    @staticmethod
    def _validate_critical_tables(conn):
        """验证数据库中的关键表是否存在

        性能优化（2026-09-02）：sqlite_master 查询平均 ~27ms/次，
        原实现在 get_connection 每次取池连接都会执行。现按 db_path 缓存
        60 秒（表结构在运行期几乎不变；set_db_path 切库时按新路径重新检查）。
        """
        # 获取该连接所属的数据库路径作为缓存键
        # 延迟导入：避免与 db_utils 的循环依赖（mixin 无法在模块级 import db_utils —— 此时 DatabaseUtils 类尚未定义）。
        from db_utils import DatabaseUtils
        db_path = DatabaseUtils._conn_db_paths.get(id(conn)) or "unknown"
        now = time.time()
        cached = DatabaseUtils._critical_tables_cache.get(db_path)
        if cached and (now - cached[0]) < 60:
            return cached[1]

        try:
            cursor = conn.cursor()
            critical_tables = ['contracts', 'reminder_settings', 'rent_records']
            table_missing = False

            for table in critical_tables:
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
                exists = cursor.fetchone() is not None
                # 将表存在状态日志降级为DEBUG级别，减少日志冗余
                if not exists:
                    table_missing = True
                    log_error(f"检测到关键表 {table} 不存在")
                    break

            result = not table_missing
            DatabaseUtils._critical_tables_cache[db_path] = (now, result)
            return result
        except Exception as e:
            log_error(f"验证关键表时出错: {str(e)}")
            DatabaseUtils._critical_tables_cache[db_path] = (now, False)
            return False

    @staticmethod
    def ensure_operation_logs_table_exists(conn):
        """确保operation_logs表存在于数据库中"""
        try:
            cursor = conn.cursor()
            # 创建表（如果不存在），使用IF NOT EXISTS避免查询操作
            cursor.execute('''
            CREATE TABLE IF NOT EXISTS operation_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                log_time TEXT NOT NULL,
                user_id INTEGER,
                username TEXT,
                operation_module TEXT,
                operation_content TEXT,
                operation_result TEXT,
                ip_address TEXT,
                detail TEXT
            )
            ''')
            conn.commit()
            return True
        except Exception as e:
            log_error(f"确保操作日志表存在时出错: {str(e)}")
            return False
