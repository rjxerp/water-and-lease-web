# -*- coding: utf-8 -*-
"""价格管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""

from flask import Blueprint, request, jsonify

from core import web_data as wd
from core.helpers import (
    login_required,
    admin_required,
    current_username,
    json_or_form,
    parse_pagination,
    pagination_meta,
)

bp = Blueprint("prices", __name__)

# ============ 价格 API ============

@bp.route("/api/prices")
@login_required
def api_prices():
    rt = request.args.get("resource_type", "")
    tt = request.args.get("tenant_type", "")
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total = wd.list_prices(rt, tt, page=page, size=size)
    return jsonify({"ok": True, "data": rows, "total": total, **pagination_meta(page, size, total)})


@bp.route("/api/prices", methods=["POST"])
@login_required
@admin_required
def api_price_create():
    d = json_or_form()
    try:
        pid = wd.create_price(d)
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})
    wd.log_operation(current_username(), "新增", f"新增价格: {d.get('resource_type')}/{d.get('tenant_type')}={d.get('price')}", "prices", pid)
    return jsonify({"ok": True, "id": pid})


@bp.route("/api/prices/<int:pid>", methods=["PUT"])
@login_required
@admin_required
def api_price_update(pid):
    d = json_or_form()
    try:
        wd.update_price(pid, d)
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    except (KeyError, TypeError):
        # 参数缺失/类型错误不该是 500（空 body 的探测请求曾直接把该接口打崩）
        return jsonify({"ok": False, "msg": "参数不完整：请提供资源类型、单价与开始日期"})
    wd.log_operation(current_username(), "修改", f"修改价格: {d.get('price')}", "prices", pid)
    return jsonify({"ok": True})


@bp.route("/api/prices/<int:pid>", methods=["DELETE"])
@login_required
@admin_required
def api_price_delete(pid):
    wd.delete_price(pid)
    wd.log_operation(current_username(), "删除", f"删除价格 #{pid}", "prices", pid)
    return jsonify({"ok": True})


