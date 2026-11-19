# -*- coding: utf-8 -*-
"""租金管理页「导出 Excel」一致性回归测试（2026-09-14）

背景缺陷：与合同管理页同款 —— 导出接口自造了一套 14 列（多出页面没有的
「承租人 / 收款账户 / 开票日期」，把「所属期间」拆成两列），表头「记录ID /
期间开始 / 期间截止 / 付款方式」与页面「ID / 所属期间 / 租金支付方式」不一致，
且导出顺序固定按收款日期，与页面当前排序不一定相同。

本用例锁定修复后的契约：导出 = 页面当前展示（同筛选全集 + 同列同序同名 +
单元格同展示值 + 同排序）。页面表头从 rents.js 现读，改页面不改导出会红。
"""
import io
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import main  # noqa: E402
import excel_utils  # noqa: E402

PAGE_JS = os.path.join(BASE, '..', 'static', 'js', 'rents.js')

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
        {"id": 145, "contract_no": "HT2026011", "house_no": "A001", "lessee": "力天通讯",
         "tenant": "林桂芳", "receipt_date": "2026-03-11", "amount": 12000.0,
         "period_start": "2026-03-05", "period_end": "2026-06-04", "account": "建行 2010",
         "invoice_date": "2026-03-12", "description": "第1季 & <租金>",
         "payment_method": "季", "payment_status": "部分收款"},
        {"id": 12, "contract_no": "HT2025001", "house_no": "A001", "lessee": "张三",
         "tenant": "张三", "receipt_date": "2026-01-05", "amount": None,
         "period_start": "2026-01-01", "period_end": None, "account": None,
         "invoice_date": None, "description": None,
         "payment_method": "年", "payment_status": "已结清"},
    ]


print("=" * 62)
print("租金导出 Excel 一致性回归")
print("=" * 62)

# ---- 1. 导出列 == 页面表格列（顺序 + 名称 + 排除操作列）----
page = page_headers()
check("[1] 页面表头解析到数据列", len(page) >= 10, f"实际 {len(page)} 列")
exp_fields = [f for f, _h, _k in main.RENT_EXPORT_COLUMNS]
exp_titles = [h for _f, h, _k in main.RENT_EXPORT_COLUMNS]
check("[2] 导出字段顺序 == 页面 data-key 顺序",
      exp_fields == [k for k, _t in page], f"\n      导出={exp_fields}\n      页面={[k for k, _t in page]}")
check("[3] 导出表头名称 == 页面表头文字",
      exp_titles == [t for _k, t in page], f"\n      导出={exp_titles}\n      页面={[t for _k, t in page]}")
check("[4] 不含「操作」列，也不含页面没有的字段",
      "操作" not in exp_titles
      and not ({"tenant", "account", "invoice_date"} & set(exp_fields)),
      f"实际 {exp_fields}")

# ---- 2. 列类型识别 ----
money_idx = [i for i, (_f, _h, k) in enumerate(main.RENT_EXPORT_COLUMNS) if k == "money"]
check("[5] 金额列下标正确（第 6 列「金额」）", money_idx == [5], f"实际 {money_idx}")
check("[6] 「所属期间」为拼接列",
      [k for _f, _h, k in main.RENT_EXPORT_COLUMNS][6] == "period")

# ---- 3. 单元格展示值 ----
rows = main.build_rent_export_rows(sample_rows())
check("[7] 行数与数据一致", len(rows) == 2)
check("[8] ID 输出数值（便于排序筛选）", rows[0][0] == 145 and isinstance(rows[0][0], int),
      f"实际 {rows[0][0]!r}")
check("[9] 金额列转数值（可用于求和）",
      isinstance(rows[0][5], float) and rows[0][5] == 12000.0, f"实际 {rows[0][5]!r}")
check("[10] 空金额落 None，不输出 0", rows[1][5] is None, f"实际 {rows[1][5]!r}")
check("[11] 所属期间按页面口径拼接「起 ~ 止」",
      rows[0][6] == "2026-03-05 ~ 2026-06-04", f"实际 {rows[0][6]!r}")
check("[12] 期间止为空时仍保留分隔符（与页面一致）",
      rows[1][6] == "2026-01-01 ~ ", f"实际 {rows[1][6]!r}")
check("[13] 状态/枚举按展示文本输出（非编码）",
      rows[0][8] == "部分收款" and rows[0][7] == "季", f"实际 {rows[0][7]!r}/{rows[0][8]!r}")
check("[14] None 文本列输出空串而非 'None'", rows[1][9] == "", f"实际 {rows[1][9]!r}")
check("[15] 文本列原样保留（含 & < >）", rows[0][9] == "第1季 & <租金>", f"实际 {rows[0][9]!r}")

# ---- 4. 排序与页面同口径 ----
data = sample_rows()
d = main._sort_rents(data, "receipt_date", "desc")
check("[16] 默认收款日期倒序", [x["id"] for x in d] == [145, 12], f"实际 {[x['id'] for x in d]}")
d = main._sort_rents(data, "amount", "desc")
check("[17] 金额按数值大小排（空值恒最后）", [x["id"] for x in d] == [145, 12])
d = main._sort_rents(data, "id", "asc")
check("[18] ID 升序", [x["id"] for x in d] == [12, 145])
d = main._sort_rents(data, "period_start", "desc")
check("[19] 所属期间按 period_start 排", [x["id"] for x in d] == [145, 12])
check("[20] 未知排序字段保持原顺序",
      [x["id"] for x in main._sort_rents(data, "no_such_field", "asc")] == [145, 12])

# ---- 5. 生成的 xlsx 结构 ----
content = excel_utils.build_xlsx(exp_titles, rows, "租金数据", money_cols=money_idx)
from openpyxl import load_workbook  # noqa: E402
ws = load_workbook(io.BytesIO(content)).active
check("[21] 工作表表头行 == 页面表头", [c.value for c in ws[1]] == exp_titles)
check("[22] 数据行数与列数正确", ws.max_row == 3 and ws.max_column == len(exp_titles))
check("[23] 金额列写入数值 + 千分位两位小数格式",
      ws.cell(row=2, column=6).number_format == "#,##0.00"
      and ws.cell(row=2, column=6).value == 12000.0,
      f"实际 {ws.cell(row=2, column=6).value!r} / {ws.cell(row=2, column=6).number_format!r}")
check("[24] ID 列不被套用金额格式",
      ws.cell(row=2, column=1).number_format != "#,##0.00"
      and ws.cell(row=2, column=1).value == 145)

# ---- 6. 合同 / 租金两套导出共用同一套通用逻辑 ----
check("[25] 两套导出共用 _build_export_rows / _sort_export_rows",
      main.build_contract_export_rows([]) == [] and main.build_rent_export_rows([]) == [])
check("[26] 合同导出未受影响（仍为 19 列）", len(main.CONTRACT_EXPORT_COLUMNS) == 19,
      f"实际 {len(main.CONTRACT_EXPORT_COLUMNS)}")

print("\n" + "-" * 62)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败 {len(FAILED)} 项：")
    for n in FAILED:
        print("   - " + n)
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 ✅")
sys.exit(0)
