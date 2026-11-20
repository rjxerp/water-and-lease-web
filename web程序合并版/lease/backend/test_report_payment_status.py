# -*- coding: utf-8 -*-
"""「收款状态报表」统计口径回归测试（2026-09-15 建立，2026-09-18 改为合同口径）

口径与 main._build_report 的「收款状态报表」分支一一对应：
  1. 数据来源仅 contracts（合同管理）+ rent_records（租金管理）两张表，不引入其它表；
  2. 分组基准 = 合同的权威收款状态（contracts.payment_status，唯一真源），只纳入
     合同状态 = 「执行中」的合同，其余状态（已完成 / 已中止 / 已逾期…）一律排除；
  3. 按系统三态（已结清 / 部分收款 / 未结清）分组，不合并、不新增类别；
  4. 指标 = 收款金额合计（元，该状态合同在区间内的收款之和）
          + 合同份数（该状态的执行中合同数，与是否存在收款记录无关——
            未结清合同没有收款记录也必须计入，旧版按记录分组时恒为 0 的缺陷）；
  5. 明细行 = 区间内、执行中合同的收款记录；「收款状态」列显示合同权威状态
     （租金记录的 payment_status 只是广播快照，历史行可能漂移，不作分组依据）。

隔离方案说明（重要，踩过坑）：
  DatabaseUtils.get_connection() 内部调用的是 get_db_path()，而 get_db_path() 每次都会
  用 ConfigManager 从 config.json 解析路径并**回写** _db_path —— 因此单独 set_db_path()
  指定副本库会被配置文件悄悄冲掉（曾导致本用例读到正式库而全部误判）。
  故本用例：① 用 sqlite3 的 backup API 复制一份正式库（保留完整表结构与「分」存储约定）；
  ② 清空两张表后灌入测试数据；③ 打补丁劫持 ConfigManager.get_database_path 指向副本库。
  正式库全程只读，不做任何写入。
"""
import os
import shutil
import sqlite3
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
sys.path.insert(0, BASE)

# Task #21：硬编码库路径在本机已不存在（正式库为 ZHMY_Contract_SQLite_2026A.db），
# 改走 test_support.resolve_source_db() 动态定位；找不到时明确跳过。
from test_support import purge_test_dir  # noqa: E402
import test_support as _ts  # noqa: E402
REAL_DB = _ts.resolve_source_db(verbose=True)
if not REAL_DB:
    print("  [SKIP] 无可用 lease 数据库源，本套件跳过")
    sys.exit(0)
# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _report_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默吞掉，
# 残留的 .db 会让下一轮撞 UNIQUE 约束 → 随机红。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="report_test_")
if os.path.exists(TEST_DIR):
    purge_test_dir(TEST_DIR)
os.makedirs(TEST_DIR, exist_ok=True)
DB = os.path.join(TEST_DIR, "report.db")

# ---- ① 复制正式库（只读来源，写入副本）----
try:  # Task #21：WAL 库 mode=ro 失败时退到 immutable=1（与 test_support 同策略）
    _src = sqlite3.connect('file:' + REAL_DB.replace(chr(92), '/') + '?mode=ro', uri=True)
except sqlite3.OperationalError:
    _src = sqlite3.connect('file:' + REAL_DB.replace(chr(92), '/') + '?mode=ro&immutable=1', uri=True)
_dst = sqlite3.connect(DB)
with _dst:
    _src.backup(_dst)
_src.close()
_dst.close()

# ---- ② 清空两张表并灌入测试数据 ----
conn = sqlite3.connect(DB)
conn.execute("DELETE FROM rent_records")
conn.execute("DELETE FROM contracts")
conn.commit()

YUAN = 100  # 1 元 = 100 分（库内金额以分存储）


def mk_contract(no, status, pay_status="未结清"):
    conn.execute(
        "INSERT INTO contracts (contract_no, sign_date, sign_year_month, house_no, house_location,"
        " house_area, lessor, lessee, tenant, tenant_id, tenant_phone, start_date, end_date, status,"
        " payment_method, monthly_rent, total_rent, annual_rent, deposit, usage, utility_method,"
        " payment_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, "2026-01-01", "2026-01", "A1", "测试地址", 100.0, "出租方", "承租方-" + no,
         "承租方-" + no, "ID-" + no, "13800000000", "2026-01-01", "2026-12-31", status,
         "转账", 4000 * YUAN, 48000 * YUAN, 48000 * YUAN, 0, "商业", "自理", pay_status))


def mk_rent(no, date, amount_yuan, pay_status, period_start="2026-01-01", period_end="2026-12-31"):
    conn.execute(
        "INSERT INTO rent_records (contract_no, lessee, tenant, receipt_date, amount,"
        " period_start, period_end, payment_status) VALUES (?,?,?,?,?,?,?,?)",
        (no, "承租方-" + no, "承租方-" + no, date, amount_yuan * YUAN,
         period_start, period_end, pay_status))


# C1：执行中，3 笔租金（同为部分收款）→ 份数只算 1，金额 = 三笔之和 36000
mk_contract("C1", "执行中", "部分收款")
mk_rent("C1", "2026-03-01", 12000, "部分收款", "2026-01-01", "2026-03-31")
mk_rent("C1", "2026-06-01", 12000, "部分收款", "2026-04-01", "2026-06-30")
mk_rent("C1", "2026-09-01", 12000, "部分收款", "2026-07-01", "2026-09-30")
# C2：执行中，1 笔已结清 48000
mk_contract("C2", "执行中", "已结清")
mk_rent("C2", "2026-02-01", 48000, "已结清")
# C3：执行中，1 笔未结清 5000（收款日在区间内）
mk_contract("C3", "执行中", "未结清")
mk_rent("C3", "2026-05-01", 5000, "未结清", "2026-04-01", "2026-06-30")
# D1：已完成（非执行中）→ 必须被排除
mk_contract("D1", "已完成", "已结清")
mk_rent("D1", "2026-04-01", 99999, "已结清")
# D2：已中止 → 必须被排除
mk_contract("D2", "已中止", "未结清")
mk_rent("D2", "2026-04-02", 88888, "未结清")
# D3：执行中，但收款日期在区间外（2025-12-01）→ 明细/金额必须排除（份数仍计入）
mk_contract("D3", "执行中", "已结清")
mk_rent("D3", "2025-12-01", 77777, "已结清", "2025-01-01", "2025-12-31")
# C4：执行中，未结清，且无任何收款记录 → 份数必须计入（旧版恒为 0 的缺陷修复点）
mk_contract("C4", "执行中", "未结清")
# C5：执行中，合同权威状态 = 已结清，但记录快照为「部分收款」（模拟历史快照漂移）
#     → 分组必须按合同状态：该笔 1000 计入「已结清」，明细状态列也显示「已结清」
mk_contract("C5", "执行中", "已结清")
mk_rent("C5", "2026-06-01", 1000, "部分收款", "2026-04-01", "2026-06-30")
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


# ---- 出报表：2026 全年 ----
res = main._build_report("收款状态报表", "2026-01-01", "2026-12-31")
chart = res["chart"]
idx = {lab: i for i, lab in enumerate(chart["labels"])}
print("=" * 64)
print("收款状态报表口径回归（数据源隔离到副本库）")
print("=" * 64)

check("[1] 表头 = 合同编号/承租方/收款日期/收款金额/所属期间/收款状态",
      res["headers"] == ["合同编号", "承租方", "收款日期", "收款金额", "所属期间", "收款状态"],
      f"实际 {res['headers']}")
check("[2] 分组固定为三态且不新增类别",
      chart["labels"] == ["已结清", "部分收款", "未结清"], f"实际 {chart['labels']}")

nos = sorted({r[0] for r in res["rows"]})
check("[3] 仅纳入「执行中」合同的收款明细（D1/D2 被排除；C4 无收款记录、D3 区间外不进明细）",
      nos == ["C1", "C2", "C3", "C5"], f"实际 {nos}")
check("[4] 区间外的收款记录被排除（D3 收款日 2025-12-01）",
      "D3" not in nos, f"实际 {nos}")

check("[5] 部分收款 1 份（C1；C5 的记录按合同状态归入已结清）",
      chart["counts"][idx["部分收款"]] == 1, f"实际 {chart['counts']}")
check("[6] 已结清 3 份（C2/C5/D3）/ 未结清 2 份（C3/C4，无收款记录也计入）",
      chart["counts"][idx["已结清"]] == 3 and chart["counts"][idx["未结清"]] == 2,
      f"实际 {chart['counts']}")
check("[6b] 三态份数合计 = 执行中合同总数 6",
      sum(chart["counts"]) == 6, f"实际 {chart['counts']}")

check("[7] 金额合计 = 该状态合同区间内收款之和（元）：部分收款 36000 / 已结清 49000 / 未结清 5000",
      chart["amounts"][idx["部分收款"]] == 36000.0
      and chart["amounts"][idx["已结清"]] == 49000.0
      and chart["amounts"][idx["未结清"]] == 5000.0,
      f"实际 {chart['amounts']}")
check("[8] 明细行数 = 6（C1 三笔 + C2/C3/C5 各一笔），未被去重压缩",
      len(res["rows"]) == 6, f"实际 {len(res['rows'])}")
check("[9] 明细金额已换算为元（1000 / 5000 / 12000 / 48000）",
      sorted({r[3] for r in res["rows"]}) == [1000.0, 5000.0, 12000.0, 48000.0],
      f"实际 {sorted({r[3] for r in res['rows']})}")
check("[10] 明细「所属期间」按页面口径拼接",
      any(r[4] == "2026-01-01 ~ 2026-03-31" for r in res["rows"]),
      f"实际 {[r[4] for r in res['rows']]}")
check("[11] 图表标题 = 收款状态分布", chart.get("title") == "收款状态分布")
check("[12] 导出数值列 = 收款金额（第 4 列，0 基索引 3）", res.get("money_cols") == [3],
      f"实际 {res.get('money_cols')}")
check("[17] 脏快照对齐唯一真源：C5 明细「收款状态」列显示合同权威状态「已结清」",
      all(r[5] == "已结清" for r in res["rows"] if r[0] == "C5"),
      f"实际 {[r[5] for r in res['rows'] if r[0] == 'C5']}")
check("[18] C5 的收款金额按合同状态计入「已结清」而非记录快照「部分收款」",
      chart["amounts"][idx["已结清"]] == 49000.0 and chart["amounts"][idx["部分收款"]] == 36000.0,
      f"实际 {chart['amounts']}")

# ---- 窄区间 ----
res2 = main._build_report("收款状态报表", "2026-01-01", "2026-03-31")
c2 = res2["chart"]
i2 = {lab: i for i, lab in enumerate(c2["labels"])}
check("[13] 窄区间：份数仍反映执行中合同分布（[3,1,2]，与窗口无关），部分收款金额只计期内 12000",
      c2["counts"] == [3, 1, 2] and c2["amounts"][i2["部分收款"]] == 12000.0
      and c2["amounts"][i2["已结清"]] == 48000.0 and c2["amounts"][i2["未结清"]] == 0.0,
      f"实际 {c2['counts']} {c2['amounts']}")

# ---- 空结果 ----
res3 = main._build_report("收款状态报表", "2019-01-01", "2019-12-31")
check("[14] 无收款数据时：明细为空、三态金额全 0、份数仍反映执行中合同分布",
      res3["rows"] == [] and res3["chart"]["amounts"] == [0.0, 0.0, 0.0]
      and res3["chart"]["counts"] == [3, 1, 2],
      f"实际 {res3['rows']} {res3['chart']['counts']} {res3['chart']['amounts']}")

# ---- 导出：金额列必须是「数值 + #,##0.00」，不能是文本 ----
import io  # noqa: E402
import zipfile  # noqa: E402

import excel_utils  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

xlsx = excel_utils.build_xlsx(res["headers"], res["rows"], "收款状态",
                              money_cols=res.get("money_cols"))
z = zipfile.ZipFile(io.BytesIO(xlsx))
check("[15a] xlsx 可正常打开且含工作表", "xl/worksheets/sheet1.xml" in z.namelist())
# 说明：'#,##0.00' 是 Excel 内建格式（numFmtId=4），openpyxl 不会写进 <numFmts>，
#       因此用 load_workbook 回读单元格的 number_format 来断言，而不是搜 styles.xml。
wb = load_workbook(io.BytesIO(xlsx))
ws = wb.active
fmts = {ws.cell(row=r, column=4).number_format for r in range(2, ws.max_row + 1)}
vals = [ws.cell(row=r, column=4).value for r in range(2, ws.max_row + 1)]
check("[15] 导出的收款金额套用 '#,##0.00'（MoneyCursor 的 Decimal 也要识别）",
      fmts == {"#,##0.00"}, f"实际 {fmts}")
check("[16] 金额单元格为数值型（可在 Excel 中直接求和/排序）",
      bool(vals) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals),
      f"实际 {vals[:3]}")

_cleanup_test_dir()

print("-" * 64)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败 {len(FAILED)} 项：")
    for n in FAILED:
        print("   - " + n)
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过")
sys.exit(0)
