# -*- coding: utf-8 -*-
"""「合同统计报表」统计口径回归测试（2026-09-18 新建）

口径与 main._build_report 的「合同统计报表」分支一一对应：
  1. 数据范围 = 签约日期落在所选区间的合同（沿用页面既有筛选条件）；
  2. 横轴 = 合同状态（不新增统计维度，与既有柱状图一致）；
  3. 柱值 = 该状态合同数（chart.values，旧字段保持兼容）；
  4. 折线值 = 该状态合同总金额（chart.amounts，元），**只统计**
     「已完成 / 已中止 / 执行中」三种状态（chart.amount_statuses 下发该清单）；
  5. 金额口径 = annual_rent（年租金总额），为空或 0 时回退 monthly_rent × 12
     （与 services.recalc_contract_payment_status 的基准一致）；
  6. 库内金额以「分」存储 → 报表输出「元」，两位小数（Decimal 累加，无浮点误差）。

隔离方案说明见 test_report_payment_status.py 顶部（同款：backup 副本库 + 劫持
ConfigManager.get_database_path）。正式库全程只读。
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
# _xxx_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默吞掉，
# 残留的 config.json / .db 会让下一轮读到别的库、撞 UNIQUE 约束 → 随机红。
# mkdtemp 每次都是全新目录，天然无残留。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="contract_report_test_")
if os.path.exists(TEST_DIR):
    purge_test_dir(TEST_DIR)
os.makedirs(TEST_DIR, exist_ok=True)
DB = os.path.join(TEST_DIR, "report.db")

# ---- ① 复制正式库（只读来源，写入副本）----
# 2026-09-18 加固：源库必须先过可用性校验（存在 / 非 0 字节 / 关键表齐全）。
# 旧版直接 sqlite3.connect(REAL_DB) —— 若正式库被清零，sqlite3 会把它当「空库」
# 静默接受，本套件随后在空库上跑出「no such table」而非清晰报错（事故当日即如此）。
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

# ---- ② 清空表并灌入测试数据 ----
conn = sqlite3.connect(DB)
conn.execute("DELETE FROM rent_records")
conn.execute("DELETE FROM contracts")
conn.commit()

YUAN = 100  # 1 元 = 100 分


def mk(no, sign_date, status, monthly=4000, annual=None, total=None, house="A1"):
    """annual=None → 写 0（库内该列 NOT NULL，空值表现为 0），用于验证回退 monthly_rent × 12"""
    conn.execute(
        "INSERT INTO contracts (contract_no, sign_date, sign_year_month, house_no, house_location,"
        " house_area, lessor, lessee, tenant, tenant_id, tenant_phone, start_date, end_date, status,"
        " payment_method, monthly_rent, total_rent, annual_rent, deposit, usage, utility_method,"
        " payment_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, sign_date, sign_date[:7], house, "测试地址", 100.0, "出租方", "承租方-" + no,
         "承租方-" + no, "ID-" + no, "13800000000", sign_date, "2026-12-31", status,
         "转账", monthly * YUAN, (total if total is not None else monthly * 12) * YUAN,
         (annual * YUAN if annual is not None else 0), 0, "商业", "自理", "未结清"))


# 已完成：2 份，年租分别 48000 / 36000（合计 84000）
mk("A1", "2026-02-01", "已完成", monthly=4000, annual=48000)
mk("A2", "2026-02-02", "已完成", monthly=3000, annual=36000)
# 已中止：1 份，年租 12000
mk("B1", "2026-03-01", "已中止", monthly=1000, annual=12000)
# 执行中：2 份，年租 24000 + 60000 = 84000
mk("C1", "2026-04-01", "执行中", monthly=2000, annual=24000)
mk("C2", "2026-04-02", "执行中", monthly=5000, annual=60000)
# 已逾期：不进折线（但仍应出现在柱状图中）
mk("D1", "2026-05-01", "已逾期", monthly=9000, annual=108000)
# E1：执行中，annual_rent = 0（列 NOT NULL，空值在库内表现为 0）
#     → 回退 monthly_rent × 12 = 96000
mk("E1", "2026-06-01", "执行中", monthly=8000, annual=0)
# E2：执行中，annual_rent = 0 → 同样回退 monthly_rent × 12 = 12000
mk("E2", "2026-07-01", "执行中", monthly=1000, annual=0)
# F1：区间外（2025-01-01）→ 必须被整体排除
mk("F1", "2025-01-01", "已完成", monthly=7777, annual=93324)
conn.commit()
conn.close()

# ---- ③ 劫持配置解析，确保 get_connection() 落到副本库 ----
def _cleanup_test_dir():
    try:  # 先释放连接池里的连接，否则 Windows 下打开的 .db 文件删不掉
        import db_utils as _du
        for _c in list(getattr(_du.DatabaseUtils, "_connection_pool", [])):
            try: _du.DatabaseUtils.close_connection(_c)
            except Exception: pass
    except Exception: pass
    purge_test_dir(TEST_DIR)


import config_utils  # noqa: E402
import db_utils  # noqa: E402
from db_utils import DatabaseUtils  # noqa: E402

config_utils.ConfigManager.get_database_path = classmethod(lambda cls: DB)
DatabaseUtils.set_db_path(DB)
db_utils.invalidate_db_path_cache()

import main  # noqa: E402

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  OK  {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILED.append(name)


res = main._build_report("合同统计报表", "2026-01-01", "2026-12-31")
chart = res["chart"]
idx = {lab: i for i, lab in enumerate(chart["labels"])}
print("=" * 64)
print("合同统计报报表口径回归（数据源隔离到副本库）")
print("=" * 64)

check("[1] 表头与页面列一致（8 列）",
      res["headers"] == ["合同编号", "签约日期", "承租方", "租赁开始日期", "租赁截止日期",
                         "合同状态", "月租金额", "年租金总额"],
      f"实际 {res['headers']}")
check("[2] 横轴 = 合同状态（沿用原分组维度，不新增）；只断言取值集合，不依赖 SQL 返回顺序",
      sorted(chart["labels"]) == sorted(["已完成", "已中止", "执行中", "已逾期"]), f"实际 {chart['labels']}")
check("[3] 柱值 = 该状态合同数（含不进折线的已逾期）：已完成2/已中止1/执行中4/已逾期1",
      {lab: chart["values"][idx[lab]] for lab in idx} == {"已完成": 2, "已中止": 1, "执行中": 4, "已逾期": 1},
      f"实际 {chart['values']}")
check("[4] 金额折线状态清单 = 已完成/已中止/执行中",
      chart.get("amount_statuses") == ["已完成", "已中止", "执行中"],
      f"实际 {chart.get('amount_statuses')}")
check("[5] 已完成金额 = 48000 + 36000 = 84000 元（分→元换算正确）",
      chart["amounts"][idx["已完成"]] == 84000.0, f"实际 {chart['amounts']}")
check("[6] 已中止金额 = 12000 元",
      chart["amounts"][idx["已中止"]] == 12000.0, f"实际 {chart['amounts']}")
check("[7] 执行中金额 = 24000 + 60000 + 96000(回退) + 12000(回退) = 192000 元",
      chart["amounts"][idx["执行中"]] == 192000.0, f"实际 {chart['amounts']}")
check("[8] 已逾期不在折线范围内（前端据 amount_statuses 置 null 断点）",
      "已逾期" not in chart.get("amount_statuses", []))
check("[9] 明细行 = 区间内全部合同（8 份，含已逾期），不含区间外 F1",
      len(res["rows"]) == 8 and "F1" not in {r[0] for r in res["rows"]}
      and sorted({r[0] for r in res["rows"]}) == ["A1", "A2", "B1", "C1", "C2", "D1", "E1", "E2"],
      f"实际 {len(res['rows'])} 行 {sorted({r[0] for r in res['rows']})}")
check("[10] 柱值合计 = 明细行数（同一数据源、同一筛选条件）",
      sum(chart["values"]) == len(res["rows"]) == 8,
      f"柱值合计 {sum(chart['values'])} 行数 {len(res['rows'])}")

# ---- 窄区间：只取区间内签约的合同 ----
res2 = main._build_report("合同统计报表", "2026-04-01", "2026-04-30")
c2 = res2["chart"]
i2 = {lab: i for i, lab in enumerate(c2["labels"])}
check("[11] 窄区间只统计区间内签约合同：执行中 2 份 84000 元",
      c2["labels"] == ["执行中"] and c2["values"] == [2] and c2["amounts"] == [84000.0],
      f"实际 {c2['labels']} {c2['values']} {c2['amounts']}")

# ---- 空结果：无任何合同 ----
res3 = main._build_report("合同统计报表", "2019-01-01", "2019-12-31")
check("[12] 空结果：明细/标签/柱值/金额全空（前端转空数据态）",
      res3["rows"] == [] and res3["chart"]["labels"] == []
      and res3["chart"]["values"] == [] and res3["chart"]["amounts"] == [],
      f"实际 {res3['chart']}")

# ---- 金额精度：分→元必须精确两位，不留浮点残渣 ----
# G1：年租 33333.33 元（= 3333333 分）
mk2 = sqlite3.connect(DB)
mk2.execute("INSERT INTO contracts (contract_no, sign_date, sign_year_month, house_no, house_location,"
            " house_area, lessor, lessee, tenant, tenant_id, tenant_phone, start_date, end_date, status,"
            " payment_method, monthly_rent, total_rent, annual_rent, deposit, usage, utility_method,"
            " payment_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("G1", "2026-08-01", "2026-08", "A9", "测试地址", 100.0, "出租方", "承租方-G1",
             "承租方-G1", "ID-G1", "13800000000", "2026-08-01", "2026-12-31", "已完成",
             "转账", 0, 3333333, 3333333, 0, "商业", "自理", "未结清"))
mk2.commit()
mk2.close()

res4 = main._build_report("合同统计报表", "2026-08-01", "2026-08-31")
c4 = res4["chart"]
check("[13] 分→元精确换算（3333333 分 = 33333.33 元，无浮点残渣）",
      c4["amounts"] == [33333.33], f"实际 {c4['amounts']}")

_cleanup_test_dir()

print("-" * 64)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败 {len(FAILED)} 项：")
    for n in FAILED:
        print("   - " + n)
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过")
sys.exit(0)
