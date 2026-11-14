# -*- coding: utf-8 -*-
"""欠费管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""

from flask import Blueprint, request, jsonify

from core import web_data as wd
from core.helpers import login_required, parse_pagination, pagination_meta

from core.excel_export import (new_sheet, write_title, write_blank_row, write_header,
                               write_rows, set_column_widths, xlsx_response,
                               HEADER_FILL_PINK)

bp = Blueprint("arrears", __name__)

@bp.route("/api/arrears")
@login_required
def api_arrears():
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total, stats = wd.list_arrears(page=page, size=size)
    return jsonify({"ok": True, "data": rows, "total": total,
                    **pagination_meta(page, size, total), "stats": stats})


@bp.route("/api/arrears/export", methods=["GET"])
@login_required
def api_arrears_export():
    """导出欠费表 Excel"""
    rows, _, _ = wd.list_arrears()
    wb, ws = new_sheet("欠费明细")
    write_title(ws, "欠费明细表", "H", height=28)
    write_blank_row(ws)
    write_header(ws, ["序号", "费用月份", "租户名称", "租户类型", "应收(元)", "已收(元)",
                      "欠费(元)", "状态"], fill=HEADER_FILL_PINK)
    write_rows(ws, ([i, r["month"], r["tenant_name"], r["tenant_type"],
                     r["total_charge"], r["paid_amount"], r["arrears"], r["status"]]
                    for i, r in enumerate(rows, 1)))
    set_column_widths(ws, [6, 10, 16, 10, 12, 12, 12, 10])
    return xlsx_response(wb, "欠费明细表.xlsx")

