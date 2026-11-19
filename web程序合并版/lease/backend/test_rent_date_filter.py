# -*- coding: utf-8 -*-
"""租金管理页「收款开始日期 / 收款结束日期」查询条件回归测试（2026-09-14）

与合同管理页日期条件同款实现（共用 yearStartStr / yearEndStr / isValidDateStr）：
  ① 后端：list_rent_records / rent_statistics / 列表接口 / 两个导出接口
     都必须支持 receipt_date_from、receipt_date_to（列表与统计共用同一 WHERE 函数）；
  ② 前端：两个日期框默认「当年-01-01」「当年-12-31」，动态年度不写死；
  ③ 边界：开始日期不得晚于结束日期，清空即不限，重置恢复年度默认。
"""
import inspect
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
sys.path.insert(0, BASE)

import main  # noqa: E402
import services  # noqa: E402

PAGE_JS = os.path.join(ROOT, 'static', 'js', 'rents.js')

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        print(f"  ✗ {name} {extra}")
        FAILED.append(name)


def has_param(func, name):
    return name in inspect.signature(func).parameters


print("=" * 62)
print("租金收款日期区间查询条件回归")
print("=" * 62)

# ---- 1. 后端筛选条件构造 ----
where, params = services._rent_filter_clause()
check("[1] 无条件时不生成 WHERE", where == "" and params == [], f"实际 {where!r} {params!r}")

where, params = services._rent_filter_clause(receipt_date_from="2026-01-01")
check("[2] 仅开始日期 → receipt_date >= ?",
      "WHERE" in where and "r.receipt_date >= ?" in where and params == ["2026-01-01"],
      f"实际 {where!r} {params!r}")

where, params = services._rent_filter_clause(receipt_date_to="2026-12-31")
check("[3] 仅结束日期 → receipt_date <= ?",
      "r.receipt_date <= ?" in where and params == ["2026-12-31"], f"实际 {where!r} {params!r}")

where, params = services._rent_filter_clause(statuses=["已结清"], search="张三",
                                             receipt_date_from="2026-01-01",
                                             receipt_date_to="2026-12-31")
check("[4] 全部条件组合：4 段 AND，顺序为 状态→搜索→开始→结束",
      where.count(" AND ") == 3
      and where.index("r.payment_status IN") < where.index("LIKE")
      and where.index("LIKE") < where.index("r.receipt_date >= ?")
      and where.index("r.receipt_date >= ?") < where.index("r.receipt_date <= ?"),
      f"实际 {where!r}")
check("[5] 日期参数值进入 params 且顺序正确",
      params[-2:] == ["2026-01-01", "2026-12-31"], f"实际 {params!r}")

# ---- 2. 各层函数签名必须带新参数 ----
for label, fn in [("services.list_rent_records", services.list_rent_records),
                  ("services.rent_statistics", services.rent_statistics),
                  ("main.api_list_rents", main.api_list_rents),
                  ("main.api_export_rents_excel", main.api_export_rents_excel),
                  ("main.api_export_rents_pdf", main.api_export_rents_pdf)]:
    check(f"[6] {label} 支持 receipt_date_from / receipt_date_to",
          has_param(fn, "receipt_date_from") and has_param(fn, "receipt_date_to"))

# ---- 3. 前端页面结构 ----
with open(PAGE_JS, encoding='utf-8') as f:
    page = f.read()
check("[7] 页面含「收款开始日期」输入框且 id 与后端参数对应",
      'id="rDateFrom"' in page, "缺少 rDateFrom")
check("[8] 页面含「收款结束日期」输入框且 id 与后端参数对应",
      'id="rDateTo"' in page, "缺少 rDateTo")
check("[9] 默认值用 yearStartStr() / yearEndStr() 动态计算（不写死年份）",
      'value="${yearStartStr()}"' in page and 'value="${yearEndStr()}"' in page
      and not re.search(r'value="\d{4}-01-01"', page)
      and not re.search(r'value="\d{4}-12-31"', page),
      "默认值应为动态函数而非硬编码年份")
check("[10] 搜索按钮走统一校验入口 App.searchRents",
      re.search(r'sel\.btn\.addEventListener\("click",\s*\(\)\s*=>\s*App\.searchRents\(sel\)', page) is not None)
check("[11] 重置按钮把两个日期恢复为年度默认值",
      re.search(r'sel\.dateFrom\.value\s*=\s*yearStartStr\(\)', page) is not None
      and re.search(r'sel\.dateTo\.value\s*=\s*yearEndStr\(\)', page) is not None)
check("[12] 请求/导出均带上 receipt_date_from、receipt_date_to",
      page.count("receipt_date_from=") >= 2 and page.count("receipt_date_to=") >= 2,
      f"出现次数 {page.count('receipt_date_from=')} / {page.count('receipt_date_to=')}")
check("[13] 搜索时重置分页并给按钮加载态",
      "App._rentPage = 1" in page and re.search(r'setLoading\(sel\.btn,\s*true', page) is not None)
check("[14] 开始日期晚于结束日期时被拦下",
      "收款开始日期不能晚于结束日期" in page)
check("[15] 沿用与合同页相同的日期控件与校验函数（type=date + isValidDateStr）",
      page.count('type="date"') >= 2 and "isValidDateStr" in page)

print("\n" + "-" * 62)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败 {len(FAILED)} 项：")
    for n in FAILED:
        print("   - " + n)
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 ✅")
sys.exit(0)
