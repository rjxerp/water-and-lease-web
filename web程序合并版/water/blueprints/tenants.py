# -*- coding: utf-8 -*-
"""租户管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""

from flask import Blueprint, request, jsonify, current_app

from core import web_data as wd
from core.helpers import (make_cell_value, 
    login_required,
    admin_required,
    current_username,
    json_or_form,
    parse_pagination,
    pagination_meta,
    friendly_import_error,
    import_response,
    ImportTooLarge,
    import_too_large_response,
    collect_limited,
    open_xlsx_readonly,
    iter_xlrd_rows,
    bad_request,
)

from core.excel_export import (new_sheet, write_header, write_rows,
                               set_column_widths, xlsx_response, ALIGN_CENTER_MID)

bp = Blueprint("tenants", __name__)

# ============ 租户 API ============

@bp.route("/api/tenants")
@login_required
def api_tenants():
    kw = request.args.get("keyword", "")
    include_deactivated = request.args.get("all", "1") != "0"
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total = wd.list_tenants(kw, include_deactivated, page=page, size=size)
    return jsonify({"ok": True, "data": rows, "total": total, **pagination_meta(page, size, total)})


@bp.route("/api/tenants", methods=["POST"])
@login_required
@admin_required
def api_tenant_create():
    d = json_or_form()
    if not (d.get("name") or "").strip():
        return jsonify({"ok": False, "msg": "租户名称不能为空"})
    try:
        tid = wd.create_tenant(d)
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    wd.log_operation(current_username(), "新增", f"新增租户: {d.get('name')}", "tenants", tid)
    return jsonify({"ok": True, "id": tid})


@bp.route("/api/tenants/<int:tid>", methods=["PUT"])
@login_required
@admin_required
def api_tenant_update(tid):
    d = json_or_form()
    if not (d.get("name") or "").strip():
        return jsonify({"ok": False, "msg": "租户名称不能为空"})
    try:
        wd.update_tenant(tid, d)
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    wd.log_operation(current_username(), "修改", f"修改租户: {d.get('name')}", "tenants", tid)
    return jsonify({"ok": True})


@bp.route("/api/tenants/<int:tid>", methods=["DELETE"])
@login_required
@admin_required
def api_tenant_delete(tid):
    t = wd.get_tenant(tid)
    ok, msg = wd.delete_tenant(tid)
    if ok:
        wd.log_operation(current_username(), "删除", f"删除租户: {t['name'] if t else tid}", "tenants", tid)
    return jsonify({"ok": ok, "msg": msg})


@bp.route("/api/tenants/export", methods=["GET"])
@login_required
def api_tenants_export():
    """导出租户 Excel"""
    rows, _ = wd.list_tenants("", True)
    wb, ws = new_sheet("租户")
    write_header(ws, ["ID", "租户名称", "类型", "地址", "联系人", "电话", "邮箱", "状态"],
                 align=ALIGN_CENTER_MID)
    write_rows(ws, ([r["id"], r["name"], r["type"], r["address"], r["contact_person"],
                     r["phone"], r["email"] or "",
                     "停用" if r["deactivated"] else "正常"] for r in rows))
    set_column_widths(ws, [6, 18, 10, 28, 10, 14, 20, 8])
    return xlsx_response(wb, "租户列表.xlsx")




@bp.route("/api/tenants/import", methods=["POST"])
@login_required
@admin_required
def api_tenants_import():
    """租户 Excel 导入：表头第1行，按租户名称匹配（存在则更新，不存在则新增）"""
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "未选择文件"})
    filename = f.filename or ""
    if not (filename.endswith(".xlsx") or filename.endswith(".xls")):
        return jsonify({"ok": False, "msg": "仅支持 .xlsx / .xls 文件"})
    try:
        return import_response(_do_import_tenants(f))
    except Exception as e:
        # 详细异常只进服务端日志；返回给用户的是中文可读提示（不回显库内部信息）
        current_app.logger.warning("租户导入失败: %s", e)
        return bad_request(friendly_import_error(e))


def _do_import_tenants(f):
    # 2026-10-01（第二批 · 导入流式化）：read_only 边读边计数，超限即中止
    if f.filename.endswith(".xlsx"):
        wb, ws = open_xlsx_readonly(f)
        try:
            header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            headers = [str(v).strip() if v is not None else "" for v in header_row]
            try:
                all_rows = collect_limited(ws.iter_rows(min_row=2, values_only=True),
                                           width=len(headers))
            except ImportTooLarge:
                return import_too_large_response()
        finally:
            wb.close()
    else:
        import xlrd
        wb = xlrd.open_workbook(file_contents=f.read())
        ws = wb.sheet_by_index(0)
        headers = [str(v).strip() if v else "" for v in ws.row_values(0)]
        try:
            all_rows = collect_limited(iter_xlrd_rows(ws, 1), width=len(headers))
        except ImportTooLarge:
            return import_too_large_response()

    expected = ["租户名称", "类型", "地址", "联系人", "电话", "邮箱", "状态"]
    if "租户名称" not in headers:
        return {"ok": False, "msg": "文件格式不正确，第1行表头必须包含“租户名称”列"}

    cv = make_cell_value(headers, all_rows)

    existing = {t["name"]: t for t in wd.list_tenants("", True)[0]}
    valid_types = ["办公室", "门面", "仓库", "住宅", "其他"]
    success = 0
    failed = 0
    failed_reasons = []
    for ri in range(len(all_rows)):
        excel_row = ri + 2
        name = cv(ri, "租户名称")
        if not name:
            failed += 1; failed_reasons.append(f"第{excel_row}行：租户名称不能为空"); continue
        ttype = cv(ri, "类型") or "其他"
        if ttype not in valid_types:
            failed += 1; failed_reasons.append(f"第{excel_row}行：类型必须是{'/'.join(valid_types)}"); continue
        status_raw = cv(ri, "状态")
        deactivated = 1 if status_raw in ("停用", "1", "是", "禁用") else 0
        data = {
            "name": name, "type": ttype, "address": cv(ri, "地址"),
            "contact_person": cv(ri, "联系人"), "phone": cv(ri, "电话"),
            "email": cv(ri, "邮箱"), "deactivated": deactivated,
        }
        try:
            if name in existing:
                wd.update_tenant(existing[name]["id"], data)
            else:
                tid = wd.create_tenant(data)
                existing[name] = {"id": tid}
            success += 1
        except Exception as e:
            failed += 1; failed_reasons.append(f"第{excel_row}行：{e}")
    wd.log_operation(current_username(), "导入", f"导入租户：成功{success} 失败{failed}", "tenants")
    return {"ok": True, "msg": f"导入完成：成功 {success} 条，失败 {failed} 条", "success": success, "failed": failed, "failed_reasons": failed_reasons[:20]}


