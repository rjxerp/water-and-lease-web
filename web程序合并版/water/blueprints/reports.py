# -*- coding: utf-8 -*-
"""报表中心 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""
import io

from flask import Blueprint, request, jsonify

from core import web_data as wd
from core.helpers import (
    login_required,
    parse_int,
    _money,
    get_cjk_font,
    normalize_month,
    bad_request,
)

from core.excel_export import (
    new_sheet,
    write_title,
    write_blank_row,
    write_header,
    write_rows,
    write_total_row,
    autofit_column_widths,
    xlsx_response,
    pdf_response,
    ALIGN_CENTER,
    HEADER_FILL_BLUE,
)

bp = Blueprint("reports", __name__)

# ============ 起止年月范围（含两端）============
# 'YYYY-MM' 的字典序与时间序一致，同年 / 跨年 / 12→1 月边界都可直接比较。

# 四类报表各自的「归属年月」字段；统一在 F4 数据源处过滤，展示与导出不会漂移
_MONTH_FIELD = {
    "monthly": "month",
    "tenant_detail": "month",
    "payment_stat": "charge_month",
    "settlement": "settle_month",
}


def _parse_month_range():
    """解析 query 里的 month_start / month_end，返回 ((start, end), error)。

    - 空值 = 开放边界；两端都空 = 不限制年月（全量）。
    - 两个新参数都缺省时兼容旧 `month=` 单月参数，等价于起=止=该月。
    - 开始晚于结束自动对调，保证直接调 API 也不会取到空集或异常。
    """
    start, err = normalize_month(request.args.get("month_start"))
    if err:
        return None, err
    end, err = normalize_month(request.args.get("month_end"))
    if err:
        return None, err
    if not start and not end:
        legacy, err = normalize_month(request.args.get("month"))
        if err:
            return None, err
        if legacy:
            start = end = legacy
    if start and end and start > end:
        start, end = end, start
    return (start, end), None


def _month_cn(m):
    return "%s年%s月" % (m[:4], m[5:7])


def _range_label(start, end):
    """报表标题里展示的生效范围文案。"""
    if start and end:
        return "%s-%s" % (_month_cn(start), _month_cn(end))
    if start:
        return "%s起" % _month_cn(start)
    if end:
        return "截至%s" % _month_cn(end)
    return "全部年月"


def _range_tag(start, end):
    """下载文件名里的范围片段，只含 ASCII，避免中文/符号带来的兼容问题。"""
    if start and end:
        return "%s_%s" % (start, end)
    if start:
        return "%s_open" % start
    if end:
        return "open_%s" % end
    return "all"


def _row_month(row, field):
    try:
        return row[field] or ""
    except (KeyError, IndexError, TypeError):
        return ""


def _in_month_range(value, start, end):
    """含两端的年月比较；没有归属年月的记录不属于任何指定范围。"""
    m = str(value or "")
    if not m:
        return False
    if start and m < start:
        return False
    if end and m > end:
        return False
    return True


# ============ 报表 API ============

@bp.route("/api/reports")
@login_required
def api_reports():
    rtype = request.args.get("type", "monthly")
    rng, err = _parse_month_range()
    if err:
        return bad_request(err)
    start, end = rng
    tenant_id = request.args.get("tenant_id", "")

    # F4：统一走 api_reports_data 取数，与导出口径保持一致
    data = api_reports_data(rtype, start, end, tenant_id)
    if data is None:
        return jsonify({"ok": False, "msg": "未知报表类型"})
    rows = data["rows"]

    if rtype == "monthly":
        # 按租户类型汇总
        by_type = {}
        for r in rows:
            t = r["tenant_type"] or "其他"
            by_type.setdefault(t, {"count": 0, "water_charge": 0, "elec_charge": 0, "total": 0, "paid": 0})
            by_type[t]["count"] += 1
            by_type[t]["water_charge"] += r["water_charge"]
            by_type[t]["elec_charge"] += r["electricity_charge"]
            by_type[t]["total"] += r["total_charge"]
            by_type[t]["paid"] += r["paid_amount"]
        by_type = {t: {"count": v["count"], "water_charge": _money(v["water_charge"]),
                       "elec_charge": _money(v["elec_charge"]), "total": _money(v["total"]),
                       "paid": _money(v["paid"])} for t, v in by_type.items()}
        return jsonify({"ok": True, "rows": rows, "by_type": by_type,
                        "summary": {"count": len(rows),
                                    "total": _money(sum(r["total_charge"] for r in rows)),
                                    "paid": _money(sum(r["paid_amount"] for r in rows))}})

    if rtype == "tenant_detail":
        return jsonify({"ok": True, "rows": rows,
                        "summary": {"count": len(rows),
                                    "total": _money(sum(r["total_charge"] for r in rows)),
                                    "paid": _money(sum(r["paid_amount"] for r in rows))}})

    if rtype == "payment_stat":
        by_method = {}
        for r in rows:
            by_method.setdefault(r["payment_method"], 0)
            by_method[r["payment_method"]] += r["amount"]
        by_method = {k: _money(v) for k, v in by_method.items()}
        return jsonify({"ok": True, "rows": rows, "by_method": by_method,
                        "summary": {"count": len(rows), "total": _money(sum(r["amount"] for r in rows))}})

    if rtype == "settlement":
        return jsonify({"ok": True, "rows": rows,
                        "summary": {"count": len(rows), "total": _money(sum(r["total_amount"] for r in rows))}})

    return jsonify({"ok": False, "msg": "未知报表类型"})


@bp.route("/api/reports/export")
@login_required
def api_reports_export():
    """导出报表 Excel / PDF"""
    rtype = request.args.get("type", "monthly")
    fmt = request.args.get("fmt", "xlsx")
    rng, err = _parse_month_range()
    if err:
        return bad_request(err)
    start, end = rng
    tenant_id = request.args.get("tenant_id", "")
    data = api_reports_data(rtype, start, end, tenant_id)
    if data is None:
        return jsonify({"ok": False, "msg": "未知报表类型"})

    label, tag = _range_label(start, end), _range_tag(start, end)

    if fmt == "pdf":
        buf = _report_pdf(rtype, data, label)
        return pdf_response(buf, f"报表_{rtype}_{tag}.pdf")

    wb, ws = new_sheet({"monthly": "月度报表", "tenant_detail": "租户明细",
                        "payment_stat": "收费统计", "settlement": "结算报表"}.get(rtype, "报表"))

    if rtype == "monthly":
        write_title(ws, f"月度水电费报表（{label}）", "I", align=ALIGN_CENTER)
        write_blank_row(ws)
        write_header(ws, ["序号", "月份", "租户名称", "租户类型", "水费", "电费",
                          "总费用", "已收", "状态"],
                     fill=HEADER_FILL_BLUE, align=ALIGN_CENTER)
        write_rows(ws, ([i, r["month"], r["tenant_name"], r["tenant_type"], r["water_charge"],
                         r["electricity_charge"], r["total_charge"], r["paid_amount"], r["status"]]
                        for i, r in enumerate(data["rows"], 1)))
        write_total_row(ws, ["合计", "", "", "",
                             _money(sum(r["water_charge"] for r in data["rows"])),
                             _money(sum(r["electricity_charge"] for r in data["rows"])),
                             _money(sum(r["total_charge"] for r in data["rows"])),
                             _money(sum(r["paid_amount"] for r in data["rows"])), ""])
    elif rtype == "tenant_detail":
        write_title(ws, f"租户费用明细（{label}）", "J", align=ALIGN_CENTER)
        write_blank_row(ws)
        write_header(ws, ["序号", "月份", "租户名称", "用水量", "水费", "用电量",
                          "电费", "总费用", "已收", "状态"],
                     fill=HEADER_FILL_BLUE, align=ALIGN_CENTER)
        write_rows(ws, ([i, r["month"], r["tenant_name"], r["water_usage"], r["water_charge"],
                         r["electricity_usage"], r["electricity_charge"], r["total_charge"],
                         r["paid_amount"], r["status"]]
                        for i, r in enumerate(data["rows"], 1)))
    elif rtype == "payment_stat":
        write_title(ws, f"收费统计报表（{label}）", "G", align=ALIGN_CENTER)
        write_blank_row(ws)
        write_header(ws, ["序号", "费用月份", "收费日期", "租户名称", "金额", "收费方式", "收费人"],
                     fill=HEADER_FILL_BLUE, align=ALIGN_CENTER)
        write_rows(ws, ([i, r["charge_month"], r["payment_date"], r["tenant_name"], r["amount"],
                         r["payment_method"], r["payer"]]
                        for i, r in enumerate(data["rows"], 1)))
        write_total_row(ws, ["合计", "", "", "",
                             _money(sum(r["amount"] for r in data["rows"])), "", ""])
    elif rtype == "settlement":
        write_title(ws, f"结算报表（{label}）", "F", align=ALIGN_CENTER)
        write_blank_row(ws)
        write_header(ws, ["序号", "结算月份", "结算日期", "金额", "出纳", "备注"],
                     fill=HEADER_FILL_BLUE, align=ALIGN_CENTER)
        write_rows(ws, ([i, r["settle_month"], r["settle_date"], r["total_amount"],
                         r["cashier"], r["notes"]]
                        for i, r in enumerate(data["rows"], 1)))
        write_total_row(ws, ["合计", "", "", _money(sum(r["total_amount"] for r in data["rows"])), "", ""])

    autofit_column_widths(ws)
    return xlsx_response(wb, f"报表_{rtype}_{tag}.xlsx")


def api_reports_data(rtype, start, end, tenant_id):
    """报表统一数据源（F4）：展示 /api/reports 与导出 /api/reports/export 共用此函数取数，
    保证页面看到的与导出的 Excel/PDF 口径一致。

    起止年月（含两端）对四类报表统一生效，按各自的归属年月字段过滤：
    monthly / tenant_detail → month，payment_stat → charge_month，settlement → settle_month。
    两端都空时不做过滤（全量）；只有一端有值时另一端为开放边界。
    未知类型返回 None，由调用方提示。
    """
    if rtype == "monthly":
        rows = wd.list_charges()[0]
    elif rtype == "tenant_detail":
        rows = wd.list_charges(tenant_id=parse_int(tenant_id))[0]
    elif rtype == "payment_stat":
        rows = wd.list_payments()[0]
    elif rtype == "settlement":
        rows = wd.list_settlements()[0]
    else:
        return None
    if start or end:
        field = _MONTH_FIELD[rtype]
        rows = [r for r in rows if _in_month_range(_row_month(r, field), start, end)]
    return {"rows": rows}


def _report_pdf(rtype, data, label):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm

    cjk = get_cjk_font()
    cjk_font = cjk or "Helvetica"

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=15 * mm)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("TitleCN", parent=styles["Title"], fontSize=16, fontName=cjk_font)
    cell_style = ParagraphStyle("CellCN", parent=styles["Normal"], fontSize=9, alignment=1, fontName=cjk_font)

    # 评测报告 P2-5（2026-10-02 补修）：Paragraph 按 XML 解析富文本，
    # 租户名/收费人/备注等外部输入必须先转义，否则特殊字符可致渲染异常 500。
    from xml.sax.saxutils import escape as _xml_escape

    def P(text):
        return Paragraph(_xml_escape(str(text or "")), cell_style)


    if rtype == "monthly":
        title = f"月度水电费报表（{label}）"
        headers = ["序号", "月份", "租户名称", "租户类型", "水费(元)", "电费(元)", "总费用(元)", "已收(元)", "状态"]
        body = [[P(i), P(r["month"]),
                 P(r["tenant_name"]), P(r["tenant_type"] or ""),
                 P(r["water_charge"]), P(r["electricity_charge"]),
                 P(r["total_charge"]), P(r["paid_amount"]),
                 P(r["status"])]
                for i, r in enumerate(data["rows"], 1)]
        body.append(["合计", "", "", "", str(_money(sum(r["water_charge"] for r in data["rows"]))),
                     str(_money(sum(r["electricity_charge"] for r in data["rows"]))),
                     str(_money(sum(r["total_charge"] for r in data["rows"]))),
                     str(_money(sum(r["paid_amount"] for r in data["rows"]))), ""])
    elif rtype == "tenant_detail":
        title = f"租户费用明细（{label}）"
        headers = ["序号", "月份", "租户名称", "用水量(吨)", "水费(元)", "用电量(度)", "电费(元)", "总费用(元)", "已收(元)", "状态"]
        body = [[P(i), P(r["month"]),
                 P(r["tenant_name"]), P(r["water_usage"]),
                 P(r["water_charge"]), P(r["electricity_usage"]),
                 P(r["electricity_charge"]), P(r["total_charge"]),
                 P(r["paid_amount"]), P(r["status"])]
                for i, r in enumerate(data["rows"], 1)]
        body.append(["合计", "", "", "", str(_money(sum(r["water_charge"] for r in data["rows"]))), "",
                     str(_money(sum(r["electricity_charge"] for r in data["rows"]))),
                     str(_money(sum(r["total_charge"] for r in data["rows"]))),
                     str(_money(sum(r["paid_amount"] for r in data["rows"]))), ""])
    elif rtype == "payment_stat":
        title = f"收费统计报表（{label}）"
        headers = ["序号", "费用月份", "收费日期", "租户名称", "金额(元)", "收费方式", "收费人"]
        body = [[P(i), P(r["charge_month"]),
                 P(r["payment_date"]), P(r["tenant_name"]),
                 P(r["amount"]), P(r["payment_method"]),
                 P(r["payer"])] for i, r in enumerate(data["rows"], 1)]
        body.append(["合计", "", "", "", str(_money(sum(r["amount"] for r in data["rows"]))), "", ""])
    else:
        title = f"结算报表（{label}）"
        headers = ["序号", "结算月份", "结算日期", "金额(元)", "出纳", "备注"]
        body = [[P(i), P(r["settle_month"]),
                 P(r["settle_date"]), P(r["total_amount"]),
                 P(r["cashier"]), P(r["notes"] or "")]
                for i, r in enumerate(data["rows"], 1)]
        body.append(["合计", "", "", str(_money(sum(r["total_amount"] for r in data["rows"]))), "", ""])

    story = [Paragraph(_xml_escape(title), title_style), Spacer(1, 10)]
    table = Table([headers] + body, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DDEBF7")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTNAME", (0, 0), (-1, 0), cjk_font),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -2), [colors.white, colors.HexColor("#F5F7FA")]),
        ("FONTNAME", (0, -1), (-1, -1), cjk_font),
    ]))
    story.append(table)
    doc.build(story)
    buf.seek(0)
    return buf

