# -*- coding: utf-8 -*-
"""「删除续签新合同 → 复位原合同续签状态」回归测试（2026-09-17）

场景：续签 = 原合同标记 已完成/已续签 + 预填打开新合同表单。
用户删除续签产生的新合同时，必须同一事务内把原合同 is_renewed 复位为「未续签」，
使原合同能重新续签（解除 renew_contract 的「已续签不能重复续签」拦截）。

覆盖：
  1) renewed_from 精确链接：删除新合同 → 原合同复位；
  2) 复位后 renew_contract 可再次成功（待续签口径本就按状态+房屋占用判定，无需改动）；
  3) 历史数据无 renewed_from：按同房屋前序已续签合同兜底复位；
  4) renewed_from 指向不存在的合同：删除不阻塞、无异常；
  5) 原合同存在但未处于已续签状态：删除成功且原值不被破坏；
  6) add_contract 传入无效/自引用 renewed_from：静默忽略不落库；
  7) 已有收款的合同仍禁止删除（原有规则不回退）。

隔离方案：sqlite3 backup API 复制正式库 → 清空 contracts/rent_records 灌测试数据 →
劫持 ConfigManager.get_database_path 指向副本库。正式库全程只读。
"""
import os
import shutil
import sqlite3
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
sys.path.insert(0, BASE)
from test_support import purge_test_dir, resolve_source_db  # noqa: E402

REAL_DB = os.path.join(ROOT, "Data", "ZHMY_Contract_SQLite_2026.db")
# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _renew_reset_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默
# 吞掉，残留的 .db 会让下一轮撞 UNIQUE 约束 → 随机红。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="renew_reset_test_")
import atexit
def _cleanup_test_dir():
    try:  # 先释放连接池里的连接，否则 Windows 下打开的 .db 文件删不掉
        import db_utils as _du
        for _c in list(getattr(_du.DatabaseUtils, "_connection_pool", [])):
            try: _du.DatabaseUtils.close_connection(_c)
            except Exception: pass
    except Exception: pass
    purge_test_dir(TEST_DIR)
atexit.register(_cleanup_test_dir)  # T-05：运行结束即清理临时目录

if os.path.exists(TEST_DIR):
    purge_test_dir(TEST_DIR)
os.makedirs(TEST_DIR, exist_ok=True)
DB = os.path.join(TEST_DIR, "renew_reset.db")

# ---- ① 复制正式库（只读来源，写入副本）----
# 2026-09-18 加固：源库先过可用性校验，避免 0 字节正式库被 sqlite3 当空库静默接受
sys.path.insert(0, BASE)

_src_path = resolve_source_db()
if not _src_path:
    print("  [SKIP] 正式库不可用（可能被清零/损坏），请先从 backup/ 恢复后再跑本套件")
    sys.exit(0)
_src = sqlite3.connect("file:%s?mode=ro" % _src_path.replace("\\", "/"), uri=True)
_dst = sqlite3.connect(DB)
with _dst:
    _src.backup(_dst)
_src.close()
_dst.close()

# ---- ② 清空两表、补齐 renewed_from 列（模拟 ensure_schema_columns 迁移结果）并灌测试数据 ----
conn = sqlite3.connect(DB)
conn.execute("DELETE FROM rent_records")
conn.execute("DELETE FROM contracts")
_cols = {r[1] for r in conn.execute("PRAGMA table_info(contracts)").fetchall()}
if "renewed_from" not in _cols:
    conn.execute("ALTER TABLE contracts ADD COLUMN renewed_from TEXT")
conn.commit()


def mk_contract(no, house_no, sign_date, is_renewed="未续签", renewed_from=None, status="执行中"):
    conn.execute(
        "INSERT INTO contracts (contract_no, sign_date, sign_year_month, house_no, house_location,"
        " house_area, lessor, lessee, tenant, tenant_id, tenant_phone, start_date, end_date, status,"
        " payment_method, monthly_rent, total_rent, annual_rent, deposit, usage, utility_method,"
        " payment_status, is_renewed, renewed_from)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, sign_date, sign_date[:7], house_no, "测试地址", 100.0, "出租方", "承租方-" + no,
         "承租人-" + no, "ID-" + no, "13800000000", sign_date, "2027-12-31", status,
         "转账", 400000, 4800000, 4800000, 0, "商用", "自理", "未结清", is_renewed, renewed_from))


def is_renewed_of(no):
    c = sqlite3.connect(DB)
    try:
        row = c.execute("SELECT is_renewed FROM contracts WHERE contract_no = ?", (no,)).fetchone()
        return row[0] if row else None
    finally:
        c.close()


def renewed_from_of(no):
    c = sqlite3.connect(DB)
    try:
        row = c.execute("SELECT renewed_from FROM contracts WHERE contract_no = ?", (no,)).fetchone()
        return row[0] if row else None
    finally:
        c.close()


# ---- ③ 劫持配置解析，确保 get_connection() 落到副本库 ----
import config_utils  # noqa: E402
import db_utils  # noqa: E402
from db_utils import DatabaseUtils  # noqa: E402

config_utils.ConfigManager.get_database_path = classmethod(lambda cls: DB)
DatabaseUtils.set_db_path(DB)
db_utils.invalidate_db_path_cache()

import services  # noqa: E402

conn.commit()
conn.close()

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  OK  {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILED.append(name)


def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


print("=" * 64)
print("删除续签新合同 → 复位原合同续签状态 回归（数据源隔离到副本库）")
print("=" * 64)

# ---- 用例 1：renewed_from 精确链接，删除即复位 ----
conn = sqlite3.connect(DB)
mk_contract("A-101", "H1", "2025-01-01", is_renewed="未续签", status="已完成")
mk_contract("A-102", "H1", "2026-01-01", renewed_from="A-101", status="执行中")
conn.commit()
conn.close()

ok, msg = services.renew_contract("A-101", "t")
check("[1] renew_contract 将原合同标记已续签", ok and is_renewed_of("A-101") == "已续签", msg)

ok, msg = services.add_contract({
    "contract_no": "A-102R", "sign_date": "2026-06-01", "house_no": "H1",
    "house_location": "测试地址", "house_area": 100.0, "lessor": "出租方",
    "lessee": "承租方-新", "tenant": "承租人-新", "tenant_id": "ID-N",
    "tenant_phone": "13800000001", "start_date": "2026-06-01", "end_date": "2027-05-31",
    "status": "执行中", "payment_method": "年", "monthly_rent": 4000, "deposit": 0,
    "usage": "商用", "utility_method": "自理", "renewed_from": "A-101",
}, "t")
check("[2] 续签预填保存新合同成功（携带 renewed_from）", ok, msg)
check("[3] 新合同落库 renewed_from = A-101", renewed_from_of("A-102R") == "A-101",
      f"实际 {renewed_from_of('A-102R')}")

ok, msg, _ = services.delete_contract("A-102R", "t")
check("[4] 删除新合同成功且提示复位", ok and "未续签" in msg, msg)
check("[5] 原合同 is_renewed 已复位为未续签", is_renewed_of("A-101") == "未续签",
      f"实际 {is_renewed_of('A-101')}")
check("[6] 原合同状态保持已完成（待续签列表口径不变）",
      db().execute("SELECT status FROM contracts WHERE contract_no='A-101'").fetchone()[0] == "已完成")

ok, msg = services.renew_contract("A-101", "t")
check("[7] 复位后原合同可再次续签（解除重复续签拦截）", ok, msg)

# ---- 用例 2：历史数据无 renewed_from，同房屋前序兜底 ----
conn = sqlite3.connect(DB)
mk_contract("B-201", "H2", "2025-02-01", is_renewed="已续签", status="已完成")
mk_contract("B-202", "H2", "2026-02-01", renewed_from=None, status="执行中")
conn.commit()
conn.close()

ok, msg, _ = services.delete_contract("B-202", "t")
check("[8] 无链接旧数据删除成功（兜底定位）", ok, msg)
check("[9] 兜底复位：同房屋前序已续签合同恢复未续签", is_renewed_of("B-201") == "未续签",
      f"实际 {is_renewed_of('B-201')}")

# ---- 用例 3：renewed_from 指向不存在的合同 → 删除不阻塞 ----
conn = sqlite3.connect(DB)
mk_contract("C-301", "H3", "2026-03-01", renewed_from="A-999", status="执行中")
conn.commit()
conn.close()

ok, msg, _ = services.delete_contract("C-301", "t")
check("[10] 来源合同已不存在时删除仍成功", ok, msg)

# ---- 用例 4：原合同存在但未处于已续签状态 → 不破坏原值 ----
conn = sqlite3.connect(DB)
mk_contract("D-401", "H4", "2025-04-01", is_renewed="未续签", status="已完成")
mk_contract("D-402", "H4", "2026-04-01", renewed_from="D-401", status="执行中")
conn.commit()
conn.close()

ok, msg, _ = services.delete_contract("D-402", "t")
check("[11] 原合同未续签时删除成功且原值保持未续签",
      ok and is_renewed_of("D-401") == "未续签", f"ok={ok} msg={msg}")

# ---- 用例 5：add_contract 对无效/自引用 renewed_from 静默忽略 ----
BASE_DATA = {
    "sign_date": "2026-06-01", "house_no": "H5", "house_location": "测试地址",
    "house_area": 100.0, "lessor": "出租方", "lessee": "承租方-5", "tenant": "承租人-5",
    "tenant_id": "ID-5", "tenant_phone": "13800000005",
    "start_date": "2026-06-01", "end_date": "2027-05-31", "status": "执行中",
    "payment_method": "年", "monthly_rent": 4000, "deposit": 0,
    "usage": "商用", "utility_method": "自理",
}
ok, msg = services.add_contract(dict(BASE_DATA, contract_no="E-501", renewed_from="A-999"), "t")
check("[12] 来源合同不存在 → 链接不落库（新增成功）",
      ok and renewed_from_of("E-501") is None, f"ok={ok} renewed_from={renewed_from_of('E-501')}")
ok, msg = services.add_contract(dict(BASE_DATA, contract_no="E-502", renewed_from="E-502"), "t")
check("[13] 自引用 renewed_from → 链接不落库（新增成功）",
      ok and renewed_from_of("E-502") is None, f"ok={ok} renewed_from={renewed_from_of('E-502')}")

# ---- 用例 6：已有收款的合同仍禁止删除（原规则不回退）----
conn = sqlite3.connect(DB)
mk_contract("F-601", "H6", "2026-05-01", renewed_from="A-101", status="执行中")
conn.execute("INSERT INTO rent_records (contract_no, lessee, tenant, receipt_date, amount,"
             " period_start, period_end, payment_status) VALUES (?,?,?,?,?,?,?,?)",
             ("F-601", "承租方-F", "承租人-F", "2026-06-01", 120000,
              "2026-05-01", "2026-07-31", "部分收款"))
conn.commit()
conn.close()

ok, msg, cnt = services.delete_contract("F-601", "t")
check("[14] 有收款的新合同仍禁止删除", not ok and cnt == 1, f"ok={ok} msg={msg}")
check("[15] 删除被拦截时原合同状态不受影响", is_renewed_of("A-101") == "已续签",
      f"实际 {is_renewed_of('A-101')}")

# ---- 汇总 ----
print("\n" + "=" * 64)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败: {', '.join(FAILED)}")
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 🎉")
sys.exit(0)
