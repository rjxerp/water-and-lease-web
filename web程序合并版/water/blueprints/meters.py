# -*- coding: utf-8 -*-
"""水电表管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""

from flask import Blueprint, request, jsonify, current_app

from core import web_data as wd
from core.helpers import (make_cell_value, 
    login_required,
    admin_required,
    current_username,
    json_or_form,
    parse_int,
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

bp = Blueprint("meters", __name__)

# ============ 水电表 API ============

@bp.route("/api/meters")
@login_required
def api_meters():
    kw = request.args.get("keyword", "")
    tenant_id = request.args.get("tenant_id", "")
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total = wd.list_meters(kw, parse_int(tenant_id), page=page, size=size)
    return jsonify({"ok": True, "data": rows, "total": total, **pagination_meta(page, size, total)})


@bp.route("/api/meters", methods=["POST"])
@login_required
@admin_required
def api_meter_create():
    d = json_or_form()
    if not (d.get("meter_no") or "").strip():
        return jsonify({"ok": False, "msg": "表编号不能为空"})
    if not d.get("tenant_id"):
        return jsonify({"ok": False, "msg": "请选择所属租户"})
    try:
        mid = wd.create_meter(d)
    except (ValueError, TypeError) as e:
        return jsonify({"ok": False, "msg": f"数据格式错误：{e}"})
    if mid is None:
        return jsonify({"ok": False, "msg": "表编号已存在，请更换"})
    wd.log_operation(current_username(), "新增", f"新增表: {d.get('meter_no')}", "meters", mid)
    return jsonify({"ok": True, "id": mid})


@bp.route("/api/meters/<int:mid>", methods=["PUT"])
@login_required
@admin_required
def api_meter_update(mid):
    d = json_or_form()
    try:
        wd.update_meter(mid, d)
    except ValueError as e:
        # 校验下沉（Task #18）后的范围/枚举错误：直接回显具体原因，
        # 否则会被下面的通用分支统一吞成"保存失败，请检查数据"
        return jsonify({"ok": False, "msg": str(e)})
    except Exception as e:
        msg = "保存失败，请检查数据"
        if "UNIQUE" in str(e) or "unique" in str(e).lower():
            msg = "表编号已存在，请更换"
        return jsonify({"ok": False, "msg": msg})
    wd.log_operation(current_username(), "修改", f"修改表: {d.get('meter_no')}", "meters", mid)
    return jsonify({"ok": True})


@bp.route("/api/meters/<int:mid>", methods=["DELETE"])
@login_required
@admin_required
def api_meter_delete(mid):
    m = wd.get_meter(mid)
    ok, msg = wd.delete_meter(mid)
    if ok:
        wd.log_operation(current_username(), "删除", f"删除表: {m['meter_no'] if m else mid}", "meters", mid)
    return jsonify({"ok": ok, "msg": msg})


@bp.route("/api/meters/export", methods=["GET"])
@login_required
def api_meters_export():
    """导出水电表 Excel"""
    rows, _ = wd.list_meters()
    wb, ws = new_sheet("水电表")
    write_header(ws, ["ID", "表编号", "表类型", "所属租户", "位置", "初始读数", "状态"],
                 align=ALIGN_CENTER_MID)
    write_rows(ws, ([r["id"], r["meter_no"], r["meter_type"], r["tenant_name"] or "",
                     r["location"], r["initial_reading"], r["status"]] for r in rows))
    set_column_widths(ws, [6, 14, 8, 20, 26, 12, 8])
    return xlsx_response(wb, "水电表列表.xlsx")




@bp.route("/api/meters/import", methods=["POST"])
@login_required
@admin_required
def api_meters_import():
    """水电表 Excel 导入：表头第1行，表编号匹配（存在则更新，不存在则新增）"""
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "未选择文件"})
    filename = f.filename or ""
    if not (filename.endswith(".xlsx") or filename.endswith(".xls")):
        return jsonify({"ok": False, "msg": "仅支持 .xlsx / .xls 文件"})
    try:
        return import_response(_do_import_meters(f))
    except Exception as e:
        # 详细异常只进服务端日志；返回给用户的是中文可读提示（不回显库内部信息）
        current_app.logger.warning("水电表导入失败: %s", e)
        return bad_request(friendly_import_error(e))


def _do_import_meters(f):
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

    if "表编号" not in headers:
        return {"ok": False, "msg": "文件格式不正确，第1行表头必须包含“表编号”列"}

    cv = make_cell_value(headers, all_rows)

    tenants = wd.list_tenants("", True)[0]
    tenant_map = {t["name"]: t for t in tenants}
    existing_meters = {m["meter_no"]: m for m in wd.list_meters()[0]}
    valid_types = ("水", "电")
    valid_status = ("正常", "停用", "维修")
    success = 0
    failed = 0
    failed_reasons = []
    for ri in range(len(all_rows)):
        excel_row = ri + 2
        meter_no = cv(ri, "表编号")
        if not meter_no:
            failed += 1; failed_reasons.append(f"第{excel_row}行：表编号不能为空"); continue
        meter_type = cv(ri, "表类型") or "水"
        if meter_type not in valid_types:
            failed += 1; failed_reasons.append(f"第{excel_row}行：表类型必须是'水'或'电'"); continue
        tenant_name = cv(ri, "所属租户")
        tenant_id = None
        if tenant_name:
            if tenant_name not in tenant_map:
                failed += 1; failed_reasons.append(f"第{excel_row}行：租户「{tenant_name}」不存在，请先导入租户"); continue
            tenant_id = tenant_map[tenant_name]["id"]
        status = cv(ri, "状态") or "正常"
        if status not in valid_status:
            failed += 1; failed_reasons.append(f"第{excel_row}行：状态必须是{'/'.join(valid_status)}"); continue
        initial_raw = cv(ri, "初始读数") or "0"
        try:
            initial = float(initial_raw)
        except (ValueError, TypeError):
            failed += 1; failed_reasons.append(f"第{excel_row}行：初始读数必须是数字"); continue
        data = {"meter_no": meter_no, "meter_type": meter_type, "tenant_id": tenant_id,
                "location": cv(ri, "位置"), "initial_reading": initial, "status": status}
        try:
            if meter_no in existing_meters:
                if existing_meters[meter_no]["tenant_id"] != tenant_id and tenant_id is not None:
                    pass  # 允许换租户
                wd.update_meter(existing_meters[meter_no]["id"], data)
            else:
                mid = wd.create_meter(data)
                if mid is None:
                    failed += 1; failed_reasons.append(f"第{excel_row}行：表编号已存在（可能类型冲突）"); continue
                existing_meters[meter_no] = {"id": mid}
            success += 1
        except Exception as e:
            failed += 1; failed_reasons.append(f"第{excel_row}行：{e}")
    wd.log_operation(current_username(), "导入", f"导入水电表：成功{success} 失败{failed}", "meters")
    return {"ok": True, "msg": f"导入完成：成功 {success} 条，失败 {failed} 条", "success": success, "failed": failed, "failed_reasons": failed_reasons[:20]}


