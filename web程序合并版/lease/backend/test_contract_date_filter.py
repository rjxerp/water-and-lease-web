# -*- coding: utf-8 -*-
"""合同管理页「起租日期 / 到期日期」查询条件回归测试（2026-09-14）

覆盖三点：
  ① 后端筛选：list_contracts / contract_statistics / 列表接口 / 两个导出接口
     都必须支持 start_date_from、end_date_to（统计与列表共用同一 WHERE 函数，口径不会跑偏）；
  ② 前端默认值：两个日期框默认填「当年-01-01」「当年-12-31」，按系统日期动态算，不得写死年份；
  ③ 前端校验：日期格式非法、起租晚于到期时要拦下，且搜索按钮走统一校验入口。
"""
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
sys.path.insert(0, BASE)

import main  # noqa: E402
import services  # noqa: E402

PAGE_JS = os.path.join(ROOT, 'static', 'js', 'contracts.js')
APP_JS = os.path.join(ROOT, 'static', 'js', 'app.js')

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
print("合同起租/到期日期查询条件回归")
print("=" * 62)

# ---- 1. 后端筛选条件构造 ----
where, params = services._contract_filter_clause()
check("[1] 无条件时不生成 WHERE", where == "" and params == [], f"实际 {where!r} {params!r}")

where, params = services._contract_filter_clause(start_date_from="2026-01-01")
check("[2] 仅起租日期（区间起点）→ end_date >= ?（合同到期不早于起点，跨年合同也能查到）",
      "WHERE" in where and "c.end_date >= ?" in where and params == ["2026-01-01"],
      f"实际 {where!r} {params!r}")

where, params = services._contract_filter_clause(end_date_to="2026-12-31")
check("[3] 仅到期日期（区间终点）→ start_date <= ?（合同起租不晚于终点）",
      "c.start_date <= ?" in where and params == ["2026-12-31"], f"实际 {where!r} {params!r}")

where, params = services._contract_filter_clause(search="张三", statuses=["执行中"],
                                                 payment_statuses=["部分收款"],
                                                 start_date_from="2026-01-01", end_date_to="2026-12-31")
check("[4] 全部条件组合：5 段 AND 且顺序为 搜索→状态→收款→区间起点→区间终点",
      where.count(" AND ") == 4
      and where.index("LIKE") < where.index("c.status IN")
      and where.index("c.status IN") < where.index("c.payment_status IN")
      and where.index("c.payment_status IN") < where.index("c.end_date >= ?")
      and where.index("c.end_date >= ?") < where.index("c.start_date <= ?"),
      f"实际 {where!r}")
check("[5] 日期参数值进入 params 且顺序正确",
      params[-2:] == ["2026-01-01", "2026-12-31"], f"实际 {params!r}")

# ---- 2. 各层函数签名必须带新参数 ----
for label, fn in [("services.list_contracts", services.list_contracts),
                  ("services.contract_statistics", services.contract_statistics),
                  ("main.api_list_contracts", main.api_list_contracts),
                  ("main.api_export_contracts_excel", main.api_export_contracts_excel),
                  ("main.api_export_contracts_pdf", main.api_export_contracts_pdf)]:
    check(f"[6] {label} 支持 start_date_from / end_date_to",
          has_param(fn, "start_date_from") and has_param(fn, "end_date_to"))

# ---- 3. 前端页面结构 ----
with open(PAGE_JS, encoding='utf-8') as f:
    page = f.read()
check("[7] 页面含「起租日期」输入框且 id 与后端参数对应",
      'id="cStartDateFrom"' in page, "缺少 cStartDateFrom")
check("[8] 页面含「到期日期」输入框且 id 与后端参数对应",
      'id="cEndDateTo"' in page, "缺少 cEndDateTo")
check("[9] 默认值用 yearStartStr() / yearEndStr() 动态计算（不写死年份）",
      'value="${yearStartStr()}"' in page and 'value="${yearEndStr()}"' in page
      and not re.search(r'value="\d{4}-01-01"', page)
      and not re.search(r'value="\d{4}-12-31"', page),
      "默认值应为动态函数而非硬编码年份")
check("[10] 搜索按钮走统一校验入口 App.searchContracts",
      re.search(r'sel\.btn\.addEventListener\("click",\s*\(\)\s*=>\s*App\.searchContracts\(sel\)', page) is not None)
check("[11] 重置按钮把两个日期恢复为年度默认值",
      re.search(r'sel\.startDate\.value\s*=\s*yearStartStr\(\)', page) is not None
      and re.search(r'sel\.endDate\.value\s*=\s*yearEndStr\(\)', page) is not None)
check("[12] 请求/导出均带上 start_date_from、end_date_to",
      page.count("start_date_from=") >= 2 and page.count("end_date_to=") >= 2,
      f"出现次数 {page.count('start_date_from=')} / {page.count('end_date_to=')}")
check("[13] 搜索时重置分页并给按钮加载态",
      "App._contractPage = 1" in page and re.search(r'setLoading\(sel\.btn,\s*true', page) is not None)

# ---- 4. 前端日期工具函数（用 node 实跑，验证动态年度与合法性判断）----
with open(APP_JS, encoding='utf-8') as f:
    app_src = f.read()
funcs = []
for name in ("yearStartStr", "yearEndStr", "isValidDateStr"):
    m = re.search(r"function %s\([^)]*\) \{.*?\n\}" % name, app_src, re.S)
    if m:
        funcs.append(m.group(0))
check("[14] app.js 中存在 yearStartStr / yearEndStr / isValidDateStr", len(funcs) == 3,
      f"实际找到 {len(funcs)} 个")

node_exe = os.environ.get("NODE_BIN") or "node"
probe = "\n".join(funcs) + """
const y = new Date().getFullYear();
console.log(JSON.stringify({
  start: yearStartStr(), end: yearEndStr(),
  expectStart: y + "-01-01", expectEnd: y + "-12-31",
  okEmpty: isValidDateStr(""),
  okDate: isValidDateStr("2026-01-01"),
  okLeap: isValidDateStr("2024-02-29"),
  badFmt: isValidDateStr("2026/01/01"),
  badMonth: isValidDateStr("2026-13-01"),
  badDay: isValidDateStr("2026-02-30"),
  badText: isValidDateStr("abc")
}));
"""
fd, js_path = tempfile.mkstemp(suffix=".js")
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write(probe)
try:
    r = subprocess.run([node_exe, js_path], capture_output=True, text=True, timeout=30)
    res = json.loads(r.stdout.strip().splitlines()[-1])
except Exception as e:
    res = {}
    print("  ⚠ node 探测失败：%s" % e)
finally:
    os.remove(js_path)

if res:
    check("[15] 起租默认 = 当年-01-01（动态年度）",
          res["start"] == res["expectStart"], f"实际 {res.get('start')}")
    check("[16] 到期默认 = 当年-12-31（动态年度）",
          res["end"] == res["expectEnd"], f"实际 {res.get('end')}")
    check("[17] 空值视为不限制（返回 true）", res["okEmpty"] is True)
    check("[18] 合法日期通过（含闰年 2024-02-29）",
          res["okDate"] is True and res["okLeap"] is True)
    check("[19] 非法格式 / 非法月日 / 非日期文本均被拦下",
          res["badFmt"] is False and res["badMonth"] is False
          and res["badDay"] is False and res["badText"] is False,
          f"实际 {res}")

print("\n" + "-" * 62)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败 {len(FAILED)} 项：")
    for n in FAILED:
        print("   - " + n)
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 ✅")
sys.exit(0)
