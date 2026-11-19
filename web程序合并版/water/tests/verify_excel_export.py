# -*- coding: utf-8 -*-
"""导出回归测试：Excel / PDF 导出的结构、样式与安全防护（第三批 Task #19 抽取公共组件后固化）。

覆盖：
  [A] core/excel_export.safe_download_name —— 下载文件名净化（非法字符/超长/扩展名保护）
  [B] 7 个 Excel 导出接口：工作表名 / 表头取值 / 表头样式 / 列宽 / 合并区域 / 页面设置
  [C] 报表类的「合计」行与自适应列宽
  [D] 公式注入防护：任何字符串单元格都不得以 = + - @ \\t 开头
  [E] PDF 报表仍正常产出
  [F] 结构性防线：蓝图里不再残留 openpyxl 样板

取数全部走固定夹具（临时替换 core.web_data 的取数函数），不读也不写任何业务库。
用法：python water/tests/verify_excel_export.py
"""
import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WATER = os.path.join(BASE, "water")
sys.path.insert(0, WATER)
# 自动化测试禁止自动拉起 Excel（否则每次导出都开一个 Excel 实例：进程堆积
# + 生成 ~$ 锁文件 + 文件被占用删不掉）。见 blueprints 里 startfile 的开关。
os.environ.setdefault("WATER_NO_AUTO_OPEN", "1")

os.chdir(WATER)

import openpyxl  # noqa: E402

import app as water_app  # noqa: E402
from core import web_data as wd  # noqa: E402
from core.excel_export import safe_download_name  # noqa: E402

flask_app = water_app.app
BAD = []


def check(label, ok, extra=""):
    print(("    OK   " if ok else "    BAD  ") + label + (("  " + str(extra)) if extra else ""))
    if not ok:
        BAD.append(label)


# ---------------------------------------------------------------- 夹具
TENANTS = [
    {"id": 1, "name": "邵阳市红旗商贸有限公司", "type": "办公室", "address": "红旗路 12 号 3 楼",
     "contact_person": "张三", "phone": "13807390001", "email": "a@example.com", "deactivated": 0},
    {"id": 2, "name": "=1+1", "type": "门面", "address": "+A 栋", "contact_person": "李四",
     "phone": "0739-1234567", "email": "", "deactivated": 1},
]
METERS = [
    {"id": 1, "meter_no": "W-0001", "meter_type": "水", "tenant_id": 1,
     "tenant_name": "邵阳市红旗商贸有限公司", "location": "1 楼水表井",
     "initial_reading": 0, "status": "正常"},
    {"id": 2, "meter_no": "E-0002", "meter_type": "电", "tenant_id": 2,
     "tenant_name": "-误填租户", "location": "2 楼配电箱", "initial_reading": 120.5, "status": "停用"},
]
# 故意把「水」放前面，用来验证抄表单导出会自己按 **[类型] 拼音升序** 重排
# （2026-11-18 起统一排序规则：电 diàn < 水 shuǐ → 电在前）
READINGS = [
    {"id": 1, "meter_type": "水", "tenant_name": "邵阳市红旗商贸有限公司",
     "previous_reading": 100, "current_reading": 135, "adjustment": 0, "usage": 35},
    {"id": 2, "meter_type": "电", "tenant_name": "=2+3",
     "previous_reading": 2000, "current_reading": 2480, "adjustment": -5, "usage": 475},
]
CHARGES = [
    {"id": 1, "month": "2026-09", "tenant_name": "邵阳市红旗商贸有限公司", "tenant_type": "办公室",
     "water_usage": 35, "water_price": 3.5, "water_charge": 122.5,
     "electricity_usage": 480, "electricity_price": 0.85, "electricity_charge": 408.0,
     "total_charge": 530.5, "paid_amount": 530.5, "status": "已收",
     "charge_date": "2026-09-20", "settle_date": "2026-09-28"},
    {"id": 2, "month": "2026-09", "tenant_name": "@未收费租户", "tenant_type": "门面",
     "water_usage": 0, "water_price": 3.5, "water_charge": 0.0,
     "electricity_usage": 12, "electricity_price": 0.85, "electricity_charge": 10.2,
     "total_charge": 10.2, "paid_amount": 0.0, "status": "未收",
     "charge_date": "", "settle_date": ""},
]
PAYMENTS = [
    {"id": 1, "charge_month": "2026-09", "payment_date": "2026-09-20",
     "tenant_name": "邵阳市红旗商贸有限公司", "amount": 530.5, "payment_method": "微信",
     "payer": "admin", "notes": "已开票", "settle_date": "2026-09-28"},
    {"id": 2, "charge_month": "2026-09", "payment_date": "2026-09-21",
     "tenant_name": "=T(A1)", "amount": 10.2, "payment_method": "现金",
     "payer": "admin", "notes": "", "settle_date": ""},
]
ARREARS = [
    {"id": 1, "month": "2026-09", "tenant_name": "邵阳市红旗商贸有限公司", "tenant_type": "办公室",
     "total_charge": 530.5, "paid_amount": 530.5, "arrears": 0.0, "status": "已收"},
    {"id": 2, "month": "2026-09", "tenant_name": "-欠费租户", "tenant_type": "门面",
     "total_charge": 10.2, "paid_amount": 0.0, "arrears": 10.2, "status": "未收"},
]
SETTLEMENTS = [
    {"id": 1, "settle_month": "2026-09", "settle_date": "2026-09-28", "total_amount": 540.7,
     "cashier": "出纳甲", "notes": "9 月结算"},
]


def install():
    wd.list_tenants = lambda *a, **k: (list(TENANTS), len(TENANTS))
    wd.list_meters = lambda *a, **k: (list(METERS), len(METERS))
    wd.list_readings = lambda *a, **k: (list(READINGS), len(READINGS))
    wd.list_charges = lambda *a, **k: (list(CHARGES), len(CHARGES))
    wd.list_payments = lambda *a, **k: (list(PAYMENTS), len(PAYMENTS))
    wd.list_arrears = lambda *a, **k: (list(ARREARS), len(ARREARS), {})
    wd.list_settlements = lambda *a, **k: (list(SETTLEMENTS), len(SETTLEMENTS))


# ---------------------------------------------------------------- 工具
def cell_value(ws, row, col):
    return ws.cell(row=row, column=col).value


def header_values(ws, row):
    return [cell_value(ws, row, c) for c in range(1, ws.max_column + 1)]


def sheet_of(resp):
    return openpyxl.load_workbook(io.BytesIO(resp.get_data())).active


def widths_of(ws):
    return [ws.column_dimensions[chr(64 + c)].width for c in range(1, ws.max_column + 1)]


def assert_common(resp, name):
    check(name + " :: 200", resp.status_code == 200, resp.status_code)
    ct = resp.headers.get("Content-Type") or ""
    check(name + " :: Content-Type 为 xlsx",
          "spreadsheetml.sheet" in ct, ct.split(";")[0])
    dispo = resp.headers.get("Content-Disposition") or ""
    check(name + " :: 附件下载且文件名 UTF-8 编码", "attachment" in dispo and "filename*=UTF-8''" in dispo)


def all_string_cells(ws):
    out = []
    for row in ws.iter_rows():
        for c in row:
            if isinstance(c.value, str):
                out.append((c.row, c.column, c.value))
    return out


def assert_no_formula_injection(name, ws):
    bad = [(r, cc, v) for r, cc, v in all_string_cells(ws) if v[:1] in "=+-@\t"]
    check(name + " :: 公式注入防护（无 = + - @ TAB 开头的文本单元格）", not bad, bad[:3])


# ---------------------------------------------------------------- 各段
def main():
    install()
    print("=" * 78)
    print("[A] safe_download_name 文件名净化")
    cases = [
        ("水电表列表.xlsx", ".xlsx", "水电表列表.xlsx"),
        ("报表_monthly_2026-09.xlsx", ".xlsx", "报表_monthly_2026-09.xlsx"),
        ("a/b:c*d?e.xlsx", ".xlsx", "a_b_c_d_e.xlsx"),
        ("x" * 60 + ".xlsx", ".xlsx", "x" * 40 + ".xlsx"),
        ("...__.xlsx", ".xlsx", "未知.xlsx"),
    ]
    for src, ext, want in cases:
        got = safe_download_name(src, ext)
        check("safe_download_name(%r) → %r" % (src[:24], got), got == want, "期望 %r" % want)

    with flask_app.test_client() as c:
        with c.session_transaction() as s:
            s["user"] = {"username": "admin", "role": "admin", "name": "admin"}

        print("\n[B1] /api/meters/export 水电表")
        wb = sheet_of(c.get("/api/meters/export"))
        check("工作表名 = 水电表", wb.title == "水电表", wb.title)
        check("表头取值", header_values(wb, 1) ==
              ["ID", "表编号", "表类型", "所属租户", "位置", "初始读数", "状态"], header_values(wb, 1))
        check("表头加粗+居中+细边框", all(
            wb.cell(row=1, column=ci).font.bold and
            wb.cell(row=1, column=ci).alignment.horizontal == "center" and
            wb.cell(row=1, column=ci).alignment.vertical == "center" and
            wb.cell(row=1, column=ci).border.left.style == "thin" for ci in range(1, 8)))
        check("表头无底色（原实现未设 fill）",
              all(wb.cell(row=1, column=ci).fill.patternType is None for ci in range(1, 8)))
        check("无合并区域", not list(wb.merged_cells.ranges), list(wb.merged_cells.ranges))
        check("列宽 [6,14,8,20,26,12,8]", widths_of(wb) == [6, 14, 8, 20, 26, 12, 8], widths_of(wb))
        check("数据行 2 行（从第 2 行起）", wb.max_row == 3, wb.max_row)
        check("数据行居中+边框", all(
            wb.cell(row=2, column=ci).alignment.horizontal == "center" and
            wb.cell(row=2, column=ci).border.top.style == "thin" for ci in range(1, 8)))
        assert_no_formula_injection("meters", wb)

        print("\n[B2] /api/tenants/export 租户")
        wb = sheet_of(c.get("/api/tenants/export"))
        check("工作表名 = 租户", wb.title == "租户", wb.title)
        check("表头取值", header_values(wb, 1) ==
              ["ID", "租户名称", "类型", "地址", "联系人", "电话", "邮箱", "状态"], header_values(wb, 1))
        check("列宽 [6,18,10,28,10,14,20,8]", widths_of(wb) == [6, 18, 10, 28, 10, 14, 20, 8], widths_of(wb))
        check("停用租户状态列显示「停用」", cell_value(wb, 3, 8) == "停用", cell_value(wb, 3, 8))
        check("『=1+1』被前缀单引号", cell_value(wb, 3, 2) == "'=1+1", cell_value(wb, 3, 2))
        assert_no_formula_injection("tenants", wb)

        print("\n[B3] /api/charges/export 费用表")
        wb = sheet_of(c.get("/api/charges/export?month=2026-09"))
        check("工作表名 = 水电费用", wb.title == "水电费用", wb.title)
        check("标题行合并 A1:M1", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:M1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("A1 标题文案", cell_value(wb, 1, 1) == "水电费用表（2026-09）", cell_value(wb, 1, 1))
        check("A1 字号 14 加粗", wb["A1"].font.size == 14 and wb["A1"].font.bold)
        check("标题行高 28", wb.row_dimensions[1].height == 28, wb.row_dimensions[1].height)
        check("第 2 行为空行", all(cell_value(wb, 2, ci) is None for ci in range(1, 14)))
        check("第 3 行表头（13 列）", header_values(wb, 3) ==
              ["序号", "租户名称", "租户类型", "用水量(吨)", "水单价", "水费", "用电量(度)",
               "电单价", "电费", "总费用(元)", "状态", "收费日期", "结算日期"], header_values(wb, 3))
        check("表头底色 DDEBF7", wb.cell(row=3, column=1).fill.fgColor.rgb == "00DDEBF7"
              or str(wb.cell(row=3, column=1).fill.fgColor.rgb).endswith("DDEBF7"),
              wb.cell(row=3, column=1).fill.fgColor.rgb)
        check("列宽 13 项", widths_of(wb) == [6, 16, 10, 12, 8, 10, 12, 8, 10, 12, 10, 12, 12], widths_of(wb))
        check("数据行 2 行（4~5 行）", wb.max_row == 5, wb.max_row)
        check("空收费日期显示为『-』（已净化）", cell_value(wb, 5, 12) == "'-", cell_value(wb, 5, 12))
        assert_no_formula_injection("charges", wb)

        print("\n[B4] /api/payments/export 收费明细")
        wb = sheet_of(c.get("/api/payments/export?month=2026-09"))
        check("工作表名 = 收费记录", wb.title == "收费记录", wb.title)
        check("标题行合并 A1:I1", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:I1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("A1 标题文案", cell_value(wb, 1, 1) == "收费明细表（2026-09）", cell_value(wb, 1, 1))
        check("第 3 行表头（9 列）", header_values(wb, 3) ==
              ["序号", "费用月份", "收费日期", "租户名称", "金额(元)", "收费方式", "收费人", "备注", "结算日期"],
              header_values(wb, 3))
        check("列宽 9 项", widths_of(wb) == [6, 10, 12, 16, 12, 10, 12, 20, 12], widths_of(wb))
        assert_no_formula_injection("payments", wb)

        print("\n[B5] /api/arrears/export 欠费明细")
        wb = sheet_of(c.get("/api/arrears/export"))
        check("工作表名 = 欠费明细", wb.title == "欠费明细", wb.title)
        check("标题行合并 A1:H1", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:H1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("A1 标题文案「欠费明细表」", cell_value(wb, 1, 1) == "欠费明细表", cell_value(wb, 1, 1))
        check("表头底色 FCE4EC", str(wb.cell(row=3, column=1).fill.fgColor.rgb).endswith("FCE4EC"),
              wb.cell(row=3, column=1).fill.fgColor.rgb)
        check("列宽 8 项", widths_of(wb) == [6, 10, 16, 10, 12, 12, 12, 10], widths_of(wb))
        assert_no_formula_injection("arrears", wb)

        print("\n[B6] /api/readings/export 抄表单（定制版式，未被抽取）")
        wb = sheet_of(c.get("/api/readings/export?month=2026-09"))
        check("工作表名 = 抄表记录", wb.title == "抄表记录", wb.title)
        check("合并区域 A1:G1 / A2:C2 / D2:E2 / F2:G2",
              sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:G1", "A2:C2", "D2:E2", "F2:G2"],
              sorted(str(r) for r in wb.merged_cells.ranges))
        check("A1 标题 = 「<月份>水电费抄表单」",
              cell_value(wb, 1, 1) == "2026-09水电费抄表单", cell_value(wb, 1, 1))
        check("A1 宋体 16 加粗", wb["A1"].font.name == "宋体" and wb["A1"].font.size == 16 and wb["A1"].font.bold)
        check("第 3 行表头", header_values(wb, 3) ==
              ["序号", "租户名称", "表类型", "上次读数", "当前读数", "调整值", "用量"], header_values(wb, 3))
        # 2026-11-18：统一排序规则 —— [类型] 按**拼音字母序**升序（电 diàn < 水 shuǐ）
        check("数据行按 类型拼音序（电→水）重排",
              cell_value(wb, 4, 3) == "电" and cell_value(wb, 5, 3) == "水",
              [cell_value(wb, 4, 3), cell_value(wb, 5, 3)])
        check("打印设置：横向 / 1 页宽 / 不限高",
              wb.page_setup.orientation == "landscape" and wb.page_setup.fitToWidth == 1
              and wb.page_setup.fitToHeight == 0,
              [wb.page_setup.orientation, wb.page_setup.fitToWidth, wb.page_setup.fitToHeight])
        check("列宽 [8,22,10,14,14,12,12]", widths_of(wb) == [8, 22, 10, 14, 14, 12, 12], widths_of(wb))
        assert_no_formula_injection("readings", wb)

        print("\n[C1] /api/reports/export?type=monthly 月度报表")
        wb = sheet_of(c.get("/api/reports/export?type=monthly&month=2026-09"))
        check("工作表名 = 月度报表", wb.title == "月度报表", wb.title)
        check("标题行合并 A1:I1", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:I1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("第 3 行表头", header_values(wb, 3) ==
              ["序号", "月份", "租户名称", "租户类型", "水费", "电费", "总费用", "已收", "状态"],
              header_values(wb, 3))
        check("第 7 行为合计行", cell_value(wb, 7, 1) == "合计", cell_value(wb, 7, 1))
        check("合计行加粗+边框", wb.cell(row=7, column=1).font.bold
              and wb.cell(row=7, column=1).border.top.style == "thin")
        check("合计值 = 水费求和", cell_value(wb, 7, 5) == 122.5, cell_value(wb, 7, 5))
        ws_w = widths_of(wb)
        check("自适应列宽落在 [10,24]", all(10 <= w <= 24 for w in ws_w), ws_w)
        assert_no_formula_injection("reports_monthly", wb)

        print("\n[C2] /api/reports/export?type=tenant_detail 租户明细")
        wb = sheet_of(c.get("/api/reports/export?type=tenant_detail&tenant_id=1"))
        check("工作表名 = 租户明细", wb.title == "租户明细", wb.title)
        check("合并 A1:J1（10 列）", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:J1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("表头 10 项", len(header_values(wb, 3)) == 10, len(header_values(wb, 3)))

        print("\n[C3] /api/reports/export?type=payment_stat 收费统计")
        wb = sheet_of(c.get("/api/reports/export?type=payment_stat&month=2026-09"))
        check("工作表名 = 收费统计", wb.title == "收费统计", wb.title)
        check("合并 A1:G1", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:G1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("合计行金额 = 2 笔求和", cell_value(wb, 7, 5) == 540.7, cell_value(wb, 7, 5))

        print("\n[C4] /api/reports/export?type=settlement 结算报表")
        wb = sheet_of(c.get("/api/reports/export?type=settlement"))
        check("工作表名 = 结算报表", wb.title == "结算报表", wb.title)
        check("合并 A1:F1", sorted(str(r) for r in wb.merged_cells.ranges) == ["A1:F1"],
              [str(r) for r in wb.merged_cells.ranges])
        check("合计行金额 = 540.7", cell_value(wb, 6, 4) == 540.7, cell_value(wb, 6, 4))

        print("\n[C5] 未知报表类型不建工作簿（原行为：先取数后建簿）")
        r = c.get("/api/reports/export?type=__nope__")
        check("返回 200 + ok=False", r.status_code == 200 and (r.get_json() or {}).get("ok") is False,
              r.status_code)

        print("\n[D] PDF 报表仍可用")
        r = c.get("/api/reports/export?type=monthly&month=2026-09&fmt=pdf")
        check("200 + application/pdf", r.status_code == 200
              and "application/pdf" in (r.headers.get("Content-Type") or ""))
        check("正文以 %PDF 开头", r.get_data()[:4] == b"%PDF", r.get_data()[:8])

        print("\n[E] 各导出接口统一走附件下载")
        for name, url in [("meters", "/api/meters/export"),
                          ("tenants", "/api/tenants/export"),
                          ("charges", "/api/charges/export?month=2026-09"),
                          ("payments", "/api/payments/export?month=2026-09"),
                          ("arrears", "/api/arrears/export"),
                          ("readings", "/api/readings/export?month=2026-09"),
                          ("reports", "/api/reports/export?type=monthly&month=2026-09")]:
            assert_common(c.get(url), name)

    print("\n[F] 结构性防线：蓝图不再残留 openpyxl 样板")
    for fname in ["meters.py", "tenants.py", "payments.py", "arrears.py", "reports.py"]:
        p = os.path.join(WATER, "blueprints", fname)
        txt = open(p, encoding="utf-8").read()
        check("%s: 0 处 openpyxl 引用" % fname, "openpyxl" not in txt,
              txt.count("openpyxl"))
        check("%s: 已接入 core.excel_export" % fname, "from core.excel_export import" in txt)
    txt = open(os.path.join(WATER, "blueprints", "charges.py"), encoding="utf-8").read()
    check("charges.py: openpyxl 仅剩「制作收款表」（自定义版式，未抽取）",
          txt.count("openpyxl") == 4, txt.count("openpyxl"))
    check("charges.py: 导出接口已接入 core.excel_export", "from core.excel_export import" in txt)

    print("\n" + "=" * 78)
    print("结果:", "全部通过" if not BAD else "有 %d 项未通过" % len(BAD))
    for b in BAD:
        print("   -", b)
    return 0 if not BAD else 1


if __name__ == "__main__":
    sys.exit(main())
