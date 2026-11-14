# -*- coding: utf-8 -*-
"""结算管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""

from flask import Blueprint, request, jsonify

from core import web_data as wd
from core.helpers import (
    login_required,
    admin_required,
    current_username,
    json_or_form,
    parse_pagination,
    pagination_meta,
    normalize_month,
    bad_request,
)

bp = Blueprint("settlements", __name__)

# ============ 结算 API ============

@bp.route("/api/settlements")
@login_required
def api_settlements():
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    kw = request.args.get("keyword", "")
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total = wd.list_settlements(month, kw, page=page, size=size)
    stats = wd.settlement_stats(month, kw)
    return jsonify({"ok": True, "data": rows, "total": total,
                    **pagination_meta(page, size, total), "stats": stats})


@bp.route("/api/settlements/calc", methods=["GET"])
@login_required
def api_settlement_calc():
    """计算当月已收金额（与桌面版 calculate_monthly_received 一致）"""
    month, err = normalize_month(request.args.get("month"), allow_empty=False)
    if err:
        return bad_request(err)
    total, count, methods = wd.calc_monthly_received(month)
    return jsonify({"ok": True, "month": month, "total": total, "count": count, "methods": methods})


@bp.route("/api/settlements", methods=["POST"])
@login_required
@admin_required
def api_settlement_create():
    d = json_or_form()
    ok, msg, sid = wd.create_settlement(d)
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    wd.log_operation(current_username(), "新增", f"新增结算: {d.get('settle_month')} {d.get('total_amount')}元", "settlements", sid)
    return jsonify({"ok": True, "id": sid})


@bp.route("/api/settlements/<int:sid>", methods=["PUT"])
@login_required
@admin_required
def api_settlement_update(sid):
    d = json_or_form()
    ok, msg, _ = wd.update_settlement(sid, d)
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    wd.log_operation(current_username(), "修改", f"修改结算 #{sid}", "settlements", sid)
    return jsonify({"ok": True})


@bp.route("/api/settlements/<int:sid>", methods=["DELETE"])
@login_required
@admin_required
def api_settlement_delete(sid):
    wd.delete_settlement(sid)
    wd.log_operation(current_username(), "删除", f"删除结算 #{sid}", "settlements", sid)
    return jsonify({"ok": True})

