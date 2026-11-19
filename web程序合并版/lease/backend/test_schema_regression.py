# -*- coding: utf-8 -*-
"""新建数据库 schema 回归测试 —— 锁死「建表模板与真实库结构漂移」问题

背景（2026-09-11 项目体检 P0-1）：
  桌面版(PyQt5)后期用 ALTER TABLE 加的列不在 db_utils.py 的 CREATE TABLE 模板里，
  导致「系统设置 → 新建数据库」产出的库缺列，添加合同/收款登记/保存提醒设置全部报
  `no such column: xxx`。本用例用代码模板真实建一个新库，再走一遍业务写入，缺一列即失败。

运行方式：
  独立运行：python test_schema_regression.py
  pytest：  pytest test_schema_regression.py -q
"""
import os
import sys
import json
import shutil
import tempfile
import sqlite3

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)

# 隔离配置（必须在 import db_utils/services 之前设置，避免读到正式库）
_TEST_TOKEN = {"dir": None}


def _setup_isolated_env():
    """创建隔离目录 + config.json，返回 (tmpdir, db_path)"""
    tmpdir = tempfile.mkdtemp(prefix="schema_regression_")
    db_path = os.path.join(tmpdir, "fresh.db")
    cfg = {
        "database_path": db_path.replace("\\", "\\\\"),
        "app_settings": {"theme": "default", "auto_backup": False, "backup_interval": 24},
        "logging": {"log_dir": os.path.join(tmpdir, "logs"), "log_level": "WARNING",
                    "max_log_size": 10485760, "backup_count": 1, "enable_console": False},
        "operation_logging": {"batch_size": 10, "max_batch_age": 60, "async_processing": False},
    }
    with open(os.path.join(tmpdir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.environ["LEASE_CONFIG_PATH"] = os.path.join(tmpdir, "config.json")
    _TEST_TOKEN["dir"] = tmpdir
    return tmpdir, db_path


def _reset_db_utils_caches():
    import db_utils
    DatabaseUtils = db_utils.DatabaseUtils
    DatabaseUtils.set_db_path(None)          # 复位路径 + 各类缓存
    DatabaseUtils._money_migrated = None
    DatabaseUtils._money_migrated_path = None
    DatabaseUtils._connection_pool = []
    DatabaseUtils._active_connections = {}
    DatabaseUtils._ensure_schema_cache = {}
    DatabaseUtils._ensure_indexes_cache = {}
    DatabaseUtils._critical_tables_cache = {}
    DatabaseUtils._integrity_check_cache = {}
    return DatabaseUtils


CONTRACT = {
    "contract_no": "SCHEMA-TEST-001", "sign_date": "2026-09-11", "house_no": "T001",
    "house_location": "测试位置", "house_area": 30.5, "lessor": "测试出租方",
    "legal_representative": "", "person_in_charge": "", "contact_phone": "",
    "lessee": "测试承租方", "tenant": "测试承租人", "tenant_id": "430502199001011234",
    "tenant_phone": "13800000000", "start_date": "2026-09-01", "end_date": "2027-08-31",
    "status": "执行中", "payment_method": "年", "monthly_rent": 1200,
    "deposit": 1200, "usage": "商用", "utility_method": "按标准收取",
    "water_fee": None, "electricity_fee": None, "remarks": "schema回归", "quarterly_rent": 3600,
    "house_type": "门面", "attachment_path": "[]", "payment_status": "未结清",
}

RENT = {
    "contract_no": "SCHEMA-TEST-001", "lessee": "测试承租方", "tenant": "测试承租人",
    "receipt_date": "2026-09-11", "amount": 1200, "period_start": "2026-09-01",
    "period_end": "2026-09-30", "account": "银行转账", "invoice_date": "2026-09-11",
    "description": "schema回归", "payment_status": "未结清", "house_no": "T001",
    "payment_method": "银行转账", "monthly_rent": "1200",
}


def test_fresh_database_is_fully_writable():
    """用代码建表模板新建库后，三类业务写入必须全部成功（缺任一历史列即失败）"""
    tmpdir, db_path = _setup_isolated_env()
    try:
        import db_utils
        import services
        DatabaseUtils = _reset_db_utils_caches()

        # 1) 用代码自己的模板建库（这是「新建数据库」按钮走的真实路径）
        ok, results = DatabaseUtils.create_empty_database(db_path)
        assert ok, "create_empty_database 失败: " + "；".join(str(r) for r in results[-5:])
        DatabaseUtils.set_db_path(db_path)

        # 2) 模板列必须覆盖真实库的全部列（按 2026-09-11 实测比对清单）
        conn = sqlite3.connect(db_path)
        real_need = {
            "contracts": ["house_type", "attachment_path", "payment_status", "is_renewed", "quarterly_rent"],
            "rent_records": ["house_no", "payment_method", "monthly_rent", "payment_status"],
            "reminder_settings": ["reminder_frequency", "enabled_reminder_types",
                                  "email_notification", "sms_notification", "screen_timeout_minutes"],
        }
        for table, cols in real_need.items():
            actual = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            missing = [c for c in cols if c not in actual]
            assert not missing, f"建表模板缺列 {table}.{missing}（会导致业务写入报 no such column）"
        conn.close()

        # 3) 业务写入必须成功
        ok, msg = services.add_contract(dict(CONTRACT), "schema_test")
        assert ok, "add_contract 失败: " + msg

        ok, msg = services.add_rent_record(dict(RENT), "schema_test")
        assert ok, "add_rent_record 失败: " + msg

        ok, msg = services.save_reminder_settings(
            {"contract_reminder_days": 30, "rent_reminder_days": 7,
             "screen_timeout_minutes": 30, "reminder_frequency": 60}, "schema_test")
        assert ok, "save_reminder_settings 失败: " + msg

        # 4) 金额以「分」落库（换算层不受模板修复影响）
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT monthly_rent, annual_rent FROM contracts WHERE contract_no=?",
                           (CONTRACT["contract_no"],)).fetchone()
        assert row is not None and abs(row[0] - 120000) < 0.01 and abs(row[1] - 1440000) < 0.01, \
            f"合同金额分存储异常: {row}"
        row = conn.execute("SELECT amount FROM rent_records WHERE contract_no=?",
                           (RENT["contract_no"],)).fetchone()
        assert row is not None and abs(row[0] - 120000) < 0.01, f"租金金额分存储异常: {row}"
        conn.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        # 还原为正式库，避免污染后续测试
        try:
            _reset_db_utils_caches()
        except Exception:
            # 测试脚本：清理失败不影响断言结果，无需处理。
            pass


def test_ensure_schema_columns_repairs_legacy_db():
    """「缺列的旧库」经正常访问层拿连接后应被自动补齐到可写状态；完整库应报 0"""
    tmpdir, db_path = _setup_isolated_env()
    try:
        import db_utils
        DatabaseUtils = _reset_db_utils_caches()
        DatabaseUtils.set_db_path(db_path)

        ok, _ = DatabaseUtils.create_empty_database(db_path)
        assert ok, "create_empty_database 失败"

        # 模拟一份"旧结构"库：重建 contracts，去掉桌面版后期加的 attachment_path
        conn = sqlite3.connect(db_path)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(contracts)").fetchall()]
        keep = [c for c in cols if c != "attachment_path"]
        conn.execute("DROP TABLE contracts")
        conn.execute("CREATE TABLE contracts (%s)" % ",".join(keep))
        conn.commit()
        conn.close()

        # 确认缺列场景已构造（用裸连接查，绕开业务层）
        conn = sqlite3.connect(db_path)
        actual = {r[1] for r in conn.execute("PRAGMA table_info(contracts)").fetchall()}
        conn.close()
        assert "attachment_path" not in actual, "缺列场景构造失败（列仍存在）"

        # 直接调幂等补列方法（业务层 add_contract 内部 get_connection 也会自动补列，
        # 故这里单独验证修复函数本身）
        DatabaseUtils._ensure_schema_cache.clear()
        conn = sqlite3.connect(db_path)
        added = DatabaseUtils.ensure_schema_columns(conn, db_path)
        conn.close()
        assert added >= 1, f"ensure_schema_columns 未补列（added={added}）"

        conn = sqlite3.connect(db_path)
        actual = {r[1] for r in conn.execute("PRAGMA table_info(contracts)").fetchall()}
        conn.close()
        assert "attachment_path" in actual, "旧库缺列未被自动补齐"

        # 补齐后再写必须成功
        import services
        ok, msg = services.add_contract(dict(CONTRACT), "schema_test")
        assert ok, "补列后 add_contract 仍失败: " + msg

        # 幂等：对结构完整的库重复调用应返回 0
        c3 = DatabaseUtils.get_connection()
        assert DatabaseUtils.ensure_schema_columns(c3, db_path) == 0
        DatabaseUtils.close_connection(c3)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        try:
            _reset_db_utils_caches()
        except Exception:
            # 测试脚本：清理失败不影响断言结果，无需处理。
            pass


if __name__ == "__main__":
    fns = [test_fresh_database_is_fully_writable, test_ensure_schema_columns_repairs_legacy_db]
    failed = 0
    print("=" * 60)
    for fn in fns:
        try:
            fn()
            print(f"  ✅ {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  ❌ {fn.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"  ❌ {fn.__name__}: 异常 {type(e).__name__}: {e}")
    print("=" * 60)
    print(f"结果: 通过 {len(fns) - failed} / {len(fns)}")
    sys.exit(1 if failed else 0)
