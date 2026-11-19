# -*- coding: utf-8 -*-
"""合同管理页「导出 Excel」一致性回归测试（2026-09-14）

背景缺陷：导出接口与页面表格长期脱节 ——
  1) 导出漏传 payment_statuses，页面按「收款情况」筛选后导出的是未筛选全量；
  2) 导出列是自造的一套（含页面没有的「最近收款期间」「总租金」，缺页面的
     「应收」「收款情况」「备注」），列名「租赁开始日期/月租金额/季租金」等
     也与页面表头「起租日期/月租/季租」不一致；
  3) 导出顺序固定按合同编号，与页面默认「签约日期倒序」不一致。

本用例锁定修复后的契约：导出 = 页面当前展示（同筛选全集 + 同列同序同名 +
单元格同展示值 + 同排序）。页面表头从 contracts.js 现读，改页面不改导出会红。
"""
import io
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import main  # noqa: E402
import excel_utils  # noqa: E402

PAGE_JS = os.path.join(BASE, '..', 'static', 'js', 'contracts.js')

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name} {extra}")
        FAILED.append(name)


def page_headers():
    """从页面模板里读出表头：只取带 data-key 的列，排除「操作」列"""
    with open(PAGE_JS, encoding='utf-8') as f:
        html = f.read()
    return re.findall(r'<th\s+data-key="([^"]+)"[^>]*>([^<]+)<span', html)


def sample_rows():
    return [
        {"contract_no": "HT2026002", "sign_date": "2026-02-01", "house_no": "A-02",
         "house_type": "商铺", "house_location": "城北路 2 号", "lessee": "李四",
         "tenant": "李四", "start_date": "2026-02-01", "end_date": "2027-01-31",
         "payment_method": "季付", "monthly_rent": 4000.0, "quarterly_rent": 12000.0,
         "annual_rent": 48000.0, "deposit": 5000.0, "received_rent": 36000.0,
         "receivable_rent": 12000.0, "payment_status": "部分收款", "status": "执行中",
         "remarks": "备注 & <测试>"},
        {"contract_no": "HT2026001", "sign_date": "2026-01-05", "house_no": "A-01",
         "house_type": "仓库", "house_location": "城北路 1 号", "lessee": "张三",
         "tenant": "张三", "start_date": "2026-01-05", "end_date": "2026-12-31",
         "payment_method": "年付", "monthly_rent": None, "quarterly_rent": "",
         "annual_rent": 100000.0, "deposit": None, "received_rent": 100000.0,
         "receivable_rent": 0.0, "payment_status": "已结清", "status": "已逾期",
         "remarks": None},
    ]


print("=" * 62)
print("合同导出 Excel 一致性回归")
print("=" * 62)

# ---- 1. 导出列 == 页面表格列（顺序 + 名称 + 排除操作列）----
page = page_headers()
check("[1] 页面表头解析到数据列", len(page) >= 19, f"实际 {len(page)} 列")
exp_fields = [f for f, _h, _k in main.CONTRACT_EXPORT_COLUMNS]
exp_titles = [h for _f, h, _k in main.CONTRACT_EXPORT_COLUMNS]
check("[2] 导出字段顺序 == 页面 data-key 顺序",
      exp_fields == [k for k, _t in page], f"\n      导出={exp_fields}\n      页面={[k for k, _t in page]}")
check("[3] 导出表头名称 == 页面表头文字",
      exp_titles == [t for _k, t in page], f"\n      导出={exp_titles}\n      页面={[t for _k, t in page]}")
check("[4] 不含「操作」列", "操作" not in exp_titles and len(exp_fields) == len(page),
      "操作列不应出现在导出列中")

# ---- 2. 金额列识别 ----
money_idx = [i for i, (_f, _h, k) in enumerate(main.CONTRACT_EXPORT_COLUMNS) if k == "money"]
check("[5] 金额列下标正确（6 个金额列）",
      money_idx == [10, 11, 12, 13, 14, 15], f"实际 {money_idx}")

# ---- 3. 单元格展示值 ----
rows = main.build_contract_export_rows(sample_rows())
check("[6] 行数与数据一致", len(rows) == 2)
check("[7] 金额列转数值（可用于求和）",
      isinstance(rows[0][10], float) and rows[0][10] == 4000.0, f"实际 {rows[0][10]!r}")
check("[8] 空金额落 None，不输出 0",
      rows[1][10] is None and rows[1][13] is None, f"实际 {rows[1][10]!r} / {rows[1][13]!r}")
check("[9] 空字符串金额落 None", rows[1][11] is None, f"实际 {rows[1][11]!r}")
check("[10] 状态/枚举按展示文本输出（非编码）",
      rows[0][16] == "部分收款" and rows[0][17] == "执行中", f"实际 {rows[0][16]!r}/{rows[0][17]!r}")
check("[11] None 文本列输出空串而非 'None'", rows[1][18] == "", f"实际 {rows[1][18]!r}")
check("[12] 文本列原样保留（含 & < >）", rows[0][18] == "备注 & <测试>", f"实际 {rows[0][18]!r}")

# ---- 4. 排序与页面同口径 ----
data = sample_rows()
d = main._sort_contracts(data, "sign_date", "desc")
check("[13] 默认签约日期倒序", [x["contract_no"] for x in d] == ["HT2026002", "HT2026001"],
      f"实际 {[x['contract_no'] for x in d]}")
d = main._sort_contracts(data, "sign_date", "asc")
check("[14] 签约日期升序", [x["contract_no"] for x in d] == ["HT2026001", "HT2026002"])
d = main._sort_contracts(data, "received_rent", "desc")
check("[15] 金额按数值大小排（非字符串）",
      [x["contract_no"] for x in d] == ["HT2026001", "HT2026002"])
mixed = [
    {"contract_no": "B", "annual_rent": 100.0},
    {"contract_no": "A", "annual_rent": None},
    {"contract_no": "C", "annual_rent": 9.0},
]
check("[16] 空值恒排最后（降序）",
      [x["contract_no"] for x in main._sort_contracts(mixed, "annual_rent", "desc")] == ["B", "C", "A"])
check("[17] 空值恒排最后（升序）",
      [x["contract_no"] for x in main._sort_contracts(mixed, "annual_rent", "asc")] == ["C", "B", "A"])
check("[18] 未知排序字段保持原顺序",
      [x["contract_no"] for x in main._sort_contracts(mixed, "no_such_field", "asc")] == ["B", "A", "C"])

# ---- 5. 生成的 xlsx 结构 ----
headers = exp_titles
content = excel_utils.build_xlsx(headers, rows, "合同数据", money_cols=money_idx)
from openpyxl import load_workbook  # noqa: E402
wb = load_workbook(io.BytesIO(content))
ws = wb.active
check("[19] 工作表表头行 == 页面表头", [c.value for c in ws[1]] == headers)
check("[20] 数据行数正确", ws.max_row == 3 and ws.max_column == len(headers))
check("[21] 金额列写入数值 + '¥ 千分位两位小数'格式",
      ws.cell(row=2, column=11).number_format == "#,##0.00"
      and ws.cell(row=2, column=11).value == 4000.0,
      f"实际 {ws.cell(row=2, column=11).value!r} / {ws.cell(row=2, column=11).number_format!r}")
check("[22] 非金额列不被套用金额格式",
      ws.cell(row=2, column=1).number_format != "#,##0.00",
      f"实际 {ws.cell(row=2, column=1).number_format!r}")
check("[23] 不传 money_cols 时兼容旧调用（纯文本写入）",
      excel_utils.build_xlsx(["列"], [["值"]], "数据")[:2] == b"PK")

print("\n" + "-" * 62)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败 {len(FAILED)} 项：")
    for n in FAILED:
        print("   - " + n)
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 ✅")
sys.exit(0)
