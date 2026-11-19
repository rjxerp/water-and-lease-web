# -*- coding: utf-8 -*-
"""抄表管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""
import io
import os
from datetime import datetime

from flask import Blueprint, request, jsonify, send_file, render_template, current_app

from core import web_data as wd
from core.helpers import (
    login_required,
    current_username,
    json_or_form,
    parse_int,
    parse_pagination,
    pagination_meta,
    _safe_filename_part,
    _sanitize_workbook,
    normalize_month,
    bad_request,
    friendly_import_error,
    import_response,
    ImportTooLarge,
    import_too_large_response,
    collect_limited,
    open_xlsx_readonly,
    iter_xlrd_rows,
)

bp = Blueprint("readings", __name__)

# ============ 抄表 API ============

@bp.route("/api/readings")
@login_required
def api_readings():
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    tenant_id = request.args.get("tenant_id", "")
    kw = request.args.get("keyword", "")
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    tid = parse_int(tenant_id)
    rows, total = wd.list_readings(month, tid, kw, page=page, size=size)
    stats = wd.reading_stats(month, tid, kw)
    return jsonify({"ok": True, "data": rows, "total": total,
                    **pagination_meta(page, size, total), "stats": stats})


@bp.route("/api/readings/options")
@login_required
def api_reading_options():
    """新增抄表时的下拉选项：租户→其表"""
    return jsonify({
        "ok": True,
        "tenants": wd.list_tenants()[0],
        "meters": wd.list_meters()[0],
    })


def _reading_over_info(d, exclude_reading_id=None):
    """预检：本次用量是否超限。返回超限详情或 None"""
    try:
        meter_id = int(d.get("meter_id") or 0)
        current = float(d.get("current_reading", 0) or 0)
        prev = float(d.get("previous_reading", 0) or 0)
        adj = float(d.get("adjustment", 0) or 0)
    except (ValueError, TypeError):
        return None
    usage = current - prev + adj
    over, last_usage, max_diff = wd.check_max_usage_difference(meter_id, usage, exclude_reading_id)
    if not over:
        return None
    return {"usage": round(usage, 2), "last_usage": last_usage, "max_diff": max_diff}


@bp.route("/api/readings", methods=["POST"])
@login_required
def api_reading_create():
    d = json_or_form()
    info = _reading_over_info(d)
    if info and not d.get("confirm_over"):
        return jsonify({"ok": False, "need_confirm": True, "over_info": info})
    try:
        ok, msg, rec = wd.create_reading(d)
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"ok": False, "msg": f"数据格式错误：{e}"})
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    wd.log_operation(current_username(), "新增", f"新增抄表 #{rec['id']}", "meter_readings", rec["id"])
    return jsonify({"ok": True, "id": rec["id"], "warning": msg, "usage": rec["usage"]})


@bp.route("/api/readings/<int:rid>", methods=["PUT"])
@login_required
def api_reading_update(rid):
    d = json_or_form()
    info = _reading_over_info(d, exclude_reading_id=rid)
    if info and not d.get("confirm_over"):
        return jsonify({"ok": False, "need_confirm": True, "over_info": info})
    try:
        ok, msg, rec = wd.update_reading(rid, d)
    except (KeyError, ValueError, TypeError) as e:
        return jsonify({"ok": False, "msg": f"数据格式错误：{e}"})
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    wd.log_operation(current_username(), "修改", f"修改抄表 #{rid}", "meter_readings", rid)
    return jsonify({"ok": True, "warning": msg, "usage": rec["usage"]})


@bp.route("/api/readings/<int:rid>", methods=["DELETE"])
@login_required
def api_reading_delete(rid):
    if wd.is_reading_charged(rid):
        return jsonify({"ok": False, "msg": "该记录已计费，无法删除（请先删除对应月份费用记录）"})
    wd.delete_reading(rid)
    wd.log_operation(current_username(), "删除", f"删除抄表 #{rid}", "meter_readings", rid)
    return jsonify({"ok": True})


@bp.route("/api/readings/batch-delete", methods=["POST"])
@login_required
def api_readings_batch_delete():
    ids = (request.get_json(silent=True) or {}).get("ids", [])
    charged = [i for i in ids if wd.is_reading_charged(i)]
    ok_ids = [i for i in ids if i not in charged]
    if ok_ids:
        wd.batch_delete_readings(ok_ids)
    if charged:
        wd.log_operation(current_username(), "批量删除",
                         f"批量删除抄表 {len(ok_ids)} 条，跳过已计费 {len(charged)} 条", "meter_readings")
        if not ok_ids:
            return jsonify({"ok": False, "msg": f"选中的 {len(charged)} 条记录均已计费，无法删除"})
        return jsonify({"ok": True, "deleted": len(ok_ids), "skipped": len(charged),
                        "msg": f"已删除 {len(ok_ids)} 条，跳过已计费 {len(charged)} 条"})
    wd.log_operation(current_username(), "批量删除", f"批量删除抄表 {len(ids)} 条", "meter_readings")
    return jsonify({"ok": True, "deleted": len(ids)})


@bp.route("/api/readings/import", methods=["POST"])
@login_required
def api_readings_import():
    """抄表 Excel 导入：表头第3行，列名匹配，格式与桌面版一致"""
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "未选择文件"})
    filename = f.filename or ""
    if not (filename.endswith(".xlsx") or filename.endswith(".xls")):
        return jsonify({"ok": False, "msg": "仅支持 .xlsx / .xls 文件"})
    try:
        return import_response(_do_import_readings(f))
    except Exception as e:
        # 详细异常只进服务端日志；返回给用户的是中文可读提示（不回显库内部信息）
        current_app.logger.warning("抄表导入失败: %s", e)
        return bad_request(friendly_import_error(e))


def _do_import_readings(f):
    """抄表 Excel 导入。兼容两种格式：
      A. 旧格式（桌面版抄表 Excel）：表头 r3，列名 = 租户名称/表编号/表类型/上次读数/当前读数/调整值/用量/抄表日期/抄表人
      B. 手抄单回填格式（手抄单导出 xlsx）：表头 r4，列名 = 序号/表号/户主/类型/上期读数/本期读数/用量/备注
         抄表员/抄表日期从第 2 行元数据串（"抄表员：xxx    抄表日期：yyy"）提取；
         调整值列缺失默认 0。
    通过"前 6 行扫描到「表号」或「租户名称」"自动定位表头行，并用列名别名映射统一字段访问。
    """
    import re
    from openpyxl.utils.datetime import from_excel
    from datetime import date, datetime as dt

    # 手抄单列名 → 内部字段名 别名映射
    HEADER_ALIASES = {
        "户主": "租户名称", "表号": "表编号", "类型": "表类型",
        "上期读数": "上次读数", "本期读数": "当前读数",
    }

    def _scan_header(lines):
        """在前 6 行里找到包含「表号」或「租户名称」的行；返回 (0based_idx, headers_list)。"""
        for i, row in enumerate(lines[:6]):
            vals = [str(v).strip() if v not in (None, "") else "" for v in row]
            if "表号" in vals or "租户名称" in vals:
                return i, vals
        return None, None

    def _parse_meta_row(s):
        """手抄单 r2 元数据串 → {reader, reading_date}（缺失字段不出现在结果里）。"""
        result = {}
        if not s:
            return result
        s = str(s)
        m = re.search(r"抄表员[：:]\s*(\S+?)(?=\s{2,}|$)", s)
        if m:
            result["reader"] = m.group(1).strip()
        m = re.search(r"抄表日期[：:]\s*([\d\-/.年月日]+)", s)
        if m:
            result["reading_date"] = m.group(1).strip()
        return result

    # 1) 读取 sheet + 扫描定位表头行 + 取 meta
    # 2026-10-01（第二批 · 导入流式化）：read_only 流式读取，边读边计数，超限即中止。
    # 注意 read_only 模式下不能用 ws[r] 随机访问，前 6 行改用 iter_rows 取。
    if f.filename.endswith(".xlsx"):
        wb, ws = open_xlsx_readonly(f)
        try:
            scan_lines = [list(r) for r in ws.iter_rows(min_row=1, max_row=6, values_only=True)]
            header_0idx, raw_headers = _scan_header(scan_lines)
            if header_0idx is None:
                return {"ok": False, "msg": "未识别到表头行（请确认前 6 行包含「表号」或「租户名称」字段）"}
            meta = _parse_meta_row(scan_lines[1][0] if len(scan_lines) > 1 else None)
            header_excel_row = header_0idx + 1        # 表头所在 1-based 行号（用于错误提示）
            try:
                all_rows = collect_limited(ws.iter_rows(min_row=header_0idx + 2, values_only=True),
                                           width=len(raw_headers))
            except ImportTooLarge:
                return import_too_large_response()
        finally:
            wb.close()
    else:
        import xlrd
        wb = xlrd.open_workbook(file_contents=f.read())
        ws = wb.sheet_by_index(0)
        scan_lines = [ws.row_values(r) for r in range(0, min(6, ws.nrows))]
        header_0idx, raw_headers = _scan_header(scan_lines)
        if header_0idx is None:
            return {"ok": False, "msg": "未识别到表头行"}
        meta_row2 = scan_lines[1][0] if len(scan_lines) > 1 else None
        meta = _parse_meta_row(meta_row2)
        header_excel_row = header_0idx + 1
        try:
            all_rows = collect_limited(iter_xlrd_rows(ws, header_0idx + 1), width=len(raw_headers))
        except ImportTooLarge:
            return import_too_large_response()

    # 2) 列名规范化（手抄单列名 → 旧格式字段名）
    norm_headers = [HEADER_ALIASES.get(h, h) for h in raw_headers]

    def _col_idx(internal):
        """按内部字段名找列下标；未找到返回 -1。"""
        for i, n in enumerate(norm_headers):
            if n == internal:
                return i
        return -1

    # 3) 必填列检查：核心字段必须有；抄表人/抄表日期可由 r2 meta 兜底；调整值列缺失允许
    core_required = ["租户名称", "表编号", "表类型", "上次读数", "当前读数", "用量"]
    missing = [h for h in core_required if h not in norm_headers]
    if missing:
        return {"ok": False, "msg": f"文件格式不正确，缺少必填列: {', '.join(missing)}"}
    has_date_col   = _col_idx("抄表日期") >= 0
    has_reader_col = _col_idx("抄表人")   >= 0
    has_adj_col    = _col_idx("调整值")   >= 0
    if not has_date_col   and not meta.get("reading_date"):
        return {"ok": False, "msg": "文件格式不正确：缺少「抄表日期」列，且第 2 行元数据中也未识别到抄表日期"}
    if not has_reader_col and not meta.get("reader"):
        return {"ok": False, "msg": "文件格式不正确：缺少「抄表人」列，且第 2 行元数据中也未识别到抄表员"}

    meters = wd.list_meters()[0]
    meter_map = {f"{m['meter_no']} ({m['meter_type']})": m for m in meters}

    failed = 0
    failed_reasons = []
    import_records = []

    def fmt_date(v):
        if v is None:
            return ""
        if isinstance(v, dt) or isinstance(v, date):
            return v.strftime("%Y-%m-%d")
        if isinstance(v, (int, float)):
            try:
                d = from_excel(v)
                return d.strftime("%Y-%m-%d")
            except Exception:
                return ""
        s = str(v).strip()
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y-%m-%d %H:%M:%S"):
            try:
                return dt.strptime(s[:19], fmt).strftime("%Y-%m-%d")
            except Exception:
                continue
        return ""

    for ri in range(len(all_rows)):
        try:
            tenant_name = str(all_rows[ri][_col_idx("租户名称")]).strip() if _col_idx("租户名称") >= 0 else ""
            meter_no = str(all_rows[ri][_col_idx("表编号")]).strip() if _col_idx("表编号") >= 0 else ""
            meter_type = str(all_rows[ri][_col_idx("表类型")]).strip() if _col_idx("表类型") >= 0 else ""
            prev_v = all_rows[ri][_col_idx("上次读数")] if _col_idx("上次读数") >= 0 else None
            curr_v = all_rows[ri][_col_idx("当前读数")] if _col_idx("当前读数") >= 0 else None
            adj_v  = all_rows[ri][_col_idx("调整值")]   if has_adj_col      else None
            reading_date = (all_rows[ri][_col_idx("抄表日期")] if has_date_col   else meta.get("reading_date", "")) or ""
            reader       = (all_rows[ri][_col_idx("抄表人")]   if has_reader_col else meta.get("reader", ""))         or ""
            excel_row = header_excel_row + 1 + ri   # 数据行 1-based 行号 = 表头行 + 1 + ri

            if not tenant_name:
                failed += 1; failed_reasons.append(f"第{excel_row}行：租户名称不能为空"); continue
            if not meter_no:
                failed += 1; failed_reasons.append(f"第{excel_row}行：表编号不能为空"); continue
            if meter_type not in ("水", "电"):
                failed += 1; failed_reasons.append(f"第{excel_row}行：表类型必须是'水'或'电'"); continue
            mkey = f"{meter_no} ({meter_type})"
            if mkey not in meter_map:
                failed += 1; failed_reasons.append(f"第{excel_row}行：水电表 '{mkey}' 不存在"); continue
            meter = meter_map[mkey]
            try:
                previous_reading = float(prev_v)
                current_reading = float(curr_v)
                adjustment_value = float(adj_v) if adj_v not in (None, "") else 0
            except (ValueError, TypeError):
                failed += 1; failed_reasons.append(f"第{excel_row}行：读数或调整值必须是数字"); continue
            usage = current_reading - previous_reading + adjustment_value
            if current_reading < previous_reading:
                failed += 1; failed_reasons.append(f"第{excel_row}行：当前读数不能小于上次读数"); continue
            date_str = fmt_date(reading_date)
            if not date_str:
                failed += 1; failed_reasons.append(f"第{excel_row}行：无效的日期格式"); continue
            if not reader:
                failed += 1; failed_reasons.append(f"第{excel_row}行：抄表人不能为空"); continue
            import_records.append({
                "row_idx": ri, "tenant_name": tenant_name, "meter_no": meter_no,
                "meter_type": meter_type, "month": date_str[:7], "date": date_str,
                "previous": previous_reading, "current": current_reading,
                "adjustment": adjustment_value, "usage": usage, "reader": str(reader).strip(),
                "meter_id": meter["id"],
            })
        except Exception as e:
            failed += 1
            failed_reasons.append(f"第{header_excel_row + 1 + ri}行：{e}")

    # 重复校验（月份+租户+表编号）
    if import_records:
        existing = wd.fetch_all(
            """SELECT substr(mr.reading_date,1,7) AS m, t.name AS tenant_name, m2.meter_no
               FROM meter_readings mr JOIN meters m2 ON mr.meter_id = m2.id
               LEFT JOIN tenants t ON m2.tenant_id = t.id"""
        )
        existing_keys = {(r["m"], (r["tenant_name"] or "").strip(), str(r["meter_no"]).strip()) for r in existing}
        dups = []
        for rec in import_records:
            key = (rec["month"], rec["tenant_name"], rec["meter_no"])
            if key in existing_keys:
                dups.append(f"第{header_excel_row + 1 + rec['row_idx']}行：{rec['month']} / {rec['tenant_name']} / {rec['meter_no']}（{rec['meter_type']}）")
        if dups:
            return {"ok": False, "msg": "检测到重复数据，本次导入已取消：\n" + "\n".join(dups)}

    # 最大用量差预检（批次内链式）
    settings = wd.get_settings()
    try:
        max_diff = float(settings.get("max_usage_difference", 0) or 0)
    except ValueError:
        max_diff = 0
    over_rows = []
    over_idx = set()
    if max_diff > 0 and import_records:
        latest_cache = {}
        for i, rec in enumerate(import_records):
            mid = rec["meter_id"]
            if mid not in latest_cache:
                last = wd.get_last_usage(mid)
                latest_cache[mid] = last["usage"] if last and last["usage"] is not None else None
            last_usage = latest_cache[mid]
            if last_usage is not None and last_usage > 0 and abs(rec["usage"] - last_usage) > max_diff:
                over_rows.append(f"第{header_excel_row + 1 + rec['row_idx']}行：{rec['tenant_name']} {rec['meter_no']} 用量 {rec['usage']}，上次用量 {last_usage}")
                over_idx.add(i)

    # 用量超限确认：HTTP 路径从 request.form 取，单元测试/脚本路径允许函数默认空字符串
    try:
        from flask import request
        resolve_over = (request.form.get("resolve_over") or "").strip()
    except Exception:
        resolve_over = ""
    if over_rows and resolve_over not in ("all", "skip"):
        # 首次提交：不落库，返回超限明细，由前端提供处理选项
        return {"ok": False, "need_over_confirm": True, "over_rows": over_rows, "max_diff": max_diff,
                "success": 0, "failed": failed, "failed_reasons": failed_reasons[:20]}
    if over_rows and resolve_over == "skip":
        # 用户选择：跳过超限行，导入其余
        import_records = [rec for i, rec in enumerate(import_records) if i not in over_idx]
    over_count = len(over_rows) if over_rows else 0

    # 保存
    success = 0
    for rec in import_records:
        wd.execute(
            "INSERT INTO meter_readings (meter_id, reading_date, current_reading, previous_reading, usage, reader, adjustment, remark) VALUES (?,?,?,?,?,?,?,?)",
            (rec["meter_id"], rec["date"], rec["current"], rec["previous"], rec["usage"], rec["reader"], rec["adjustment"], ""),
        )
        success += 1
    wd.log_operation(current_username(), "导入", f"导入抄表 {success} 条", "meter_readings")
    msg = f"导入完成：成功 {success} 条"
    if over_count and resolve_over == "all":
        msg += f"，已确认导入超限 {over_count} 行"
    elif over_count and resolve_over == "skip":
        msg += f"，已跳过超限 {over_count} 行"
    if failed:
        msg += f"，失败 {failed} 条（{'; '.join(failed_reasons[:8])}）"
    return {"ok": True, "msg": msg, "success": success, "failed": failed, "failed_reasons": failed_reasons[:20]}


@bp.route("/api/readings/export", methods=["GET"])
@login_required
def api_readings_export():
    """导出抄表表单（与图片所示格式一致）"""
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    rows, _ = wd.list_readings(month)
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "抄表记录"

    thin = Side(style="thin", color="000000")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")

    # 数据排序：**统一规则**（与手抄单打印视图 / 手抄单 Excel 完全一致）——
    # [类型] 按拼音字母序升序（电 diàn < 水 shuǐ → 电在前），
    # [类型] 相同则按 [表号] 升序；排序稳定，字段缺失有兜底档位。
    # 2026-11-18：原先这里是硬编码的「水在前、电在后」，与手抄单两处各写一份 →
    #               现在统一走 sort_table_rows()，避免行序不一致。
    all_rows = sort_table_rows(rows)

    # 标题行（第1行）
    title_text = f"{month or datetime.now().strftime('%Y年%m月')}水电费抄表单"
    ws.merge_cells("A1:G1")
    ws["A1"] = title_text
    ws["A1"].font = Font(name="宋体", size=16, bold=True)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 32

    # 信息行（第2行）
    today_str = datetime.now().strftime("%Y-%m-%d")
    ws["A2"] = f"抄表日期：{today_str}"
    ws["A2"].font = Font(name="宋体", size=11, bold=True)
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center")
    ws.merge_cells("A2:C2")

    ws["D2"] = "总水表读数："
    ws["D2"].font = Font(name="宋体", size=11, bold=True)
    ws["D2"].alignment = Alignment(horizontal="right", vertical="center")
    ws.merge_cells("D2:E2")
    ws.merge_cells("F2:G2")

    # 表头（第3行）
    headers = ["序号", "租户名称", "表类型", "上次读数", "当前读数", "调整值", "用量"]
    for ci, h in enumerate(headers, 1):
        cell = ws.cell(row=3, column=ci, value=h)
        cell.font = Font(name="宋体", size=11, bold=True)
        cell.alignment = center
        cell.border = border
    ws.row_dimensions[3].height = 22

    # 数据行（从第4行起）
    for i, r in enumerate(all_rows, 1):
        row_idx = i + 3
        vals = [i, r["tenant_name"], r["meter_type"],
                r["previous_reading"], r["current_reading"], r["adjustment"], r["usage"]]
        for ci, v in enumerate(vals, 1):
            cell = ws.cell(row=row_idx, column=ci, value=v)
            cell.font = Font(name="宋体", size=10)
            cell.alignment = center
            cell.border = border
        ws.row_dimensions[row_idx].height = 20

    # 列宽（与图片比例匹配）
    col_widths = [8, 22, 10, 14, 14, 12, 12]
    for ci, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(ci)].width = w

    # 打印设置（横向，适应一页宽）
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_options.horizontalCentered = True

    buf = io.BytesIO()
    _sanitize_workbook(wb)
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f"{month or datetime.now().strftime('%Y%m')}_水电费抄表单.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _prev_month(ym):
    """返回 ym(YYYY-MM) 的上一个月，格式 YYYY-MM；非法输入原样返回。"""
    try:
        y, m = ym.split("-")
        y, m = int(y), int(m)
    except (ValueError, AttributeError):
        return ym
    if m <= 1:
        return f"{y - 1}-12"
    return f"{y}-{m - 1:02d}"


# ============ 统一排序（打印视图与 Excel 导出共用，2026-11-18）============
# 排序规则（对所有产出 / 导出的抄表表格生效）：
#   1) 第一优先级：[类型] 升序 —— 按**字母/拼音顺序**（电 diàn < 水 shuǐ → 电在前）；
#   2) 第二优先级：[类型] 相同则按 [表号] 升序；
#   3) 排序**稳定**：所有排序键相同的行，保持原有相对顺序；
#   4) 字段缺失兜底：[类型] 缺失 → 排在所有已知类型之后；[表号] 缺失 → 排在有表号之后；
#      同一兜底档内再按 [租户名称] 升序，最后以原序（稳定）收尾。
#
# ⚠️ **单一来源**：浏览器打印视图与导出的 Excel 必须用**同一个**排序函数，
#    否则两者行序会不一致（之前「水在前/电在后」是各写一份的硬编码）。
_TYPE_PINYIN = {
    "电": "dian",   # diàn
    "水": "shui",   # shuǐ
}


def _type_sort_key(value):
    """[类型] 的排序键：(类别, 拼音或原值)。

    类别 0 = 已知类型（按拼音字母序）· 1 = 未知类型（按原值升序）· 2 = 缺失（排最后）
    """
    s = (value or "").strip() if isinstance(value, str) else ("" if value is None else str(value).strip())
    if not s:
        return (2, "", "")
    if s in _TYPE_PINYIN:
        return (0, _TYPE_PINYIN[s], "")
    return (1, s, "")


def _meter_no_sort_key(row):
    """[表号] 的排序键：(类别, 表号, 租户名称)。

    类别 0 = 有表号 · 1 = 缺失（排最后）
    """
    no = row.get("meter_no")
    s = (no or "").strip() if isinstance(no, str) else ("" if no is None else str(no).strip())
    if not s:
        return (1, "", (row.get("tenant_name") or "").strip())
    return (0, s, (row.get("tenant_name") or "").strip())


def _row_sort_key(row):
    """整行排序键：类型（拼音）→ 表号 → 租户名称。"""
    return _type_sort_key(row.get("meter_type")) + _meter_no_sort_key(row)


def sort_table_rows(rows):
    """按统一规则对抄表明细排序（**返回新列表**，不改原列表）。

    打印视图与 Excel 导出都调用它 —— 这是保证两者行序完全一致的**唯一入口**。
    Python 的 sorted 是稳定排序，排序键完全相同的行保持原有相对顺序。
    """
    return sorted(rows, key=_row_sort_key)


def _group_handcopy_items(items, group_by):
    """按分组方式把手抄表明细分组（与前端旧 groupItems 同语义：首现顺序、组内保序）。

    2026-11-18：分组结果改为**后端产物** —— items 按分组顺序展平后，
    序号再按**表格实际写出顺序**统一编号。此前序号按「租户原始序」编号，
    而「按楼栋/地址分组」会重排行序（同一地址的租户被并到一处），
    导致序号列出现跳号且非递增（1,2,5,6,3,4…）—— 违背「序号连续不间断」的要求。
    """
    if group_by != "address":
        return [{"title": "", "rows": list(items)}]
    from collections import OrderedDict
    gmap = OrderedDict()
    for it in items:
        key = it.get("address") or "（未填地址）"
        gmap.setdefault(key, []).append(it)
    return [{"title": k, "rows": v} for k, v in gmap.items()]


def _build_handcopy_data(month, tenant_id, keyword, reader, group_by):
    """手抄单页 / Excel 导出 共用的取数与 meta 构造。

    返回 (items, meta)：
      - items：**在册租户**生成的待抄表明细（每租户 水/电 各一条），
        其中「上期读数」由逐月向前回溯的历史抄表记录预填；
      - meta：页眉标题、抄表员、抄表日期、共 N 户、过滤条件等。

    2026-11-17 逻辑重写（三个关键点）：
      1. **清单来源 = 租户**（`tenants.deactivated = 0`），每租户名称提取两次
         （水一条、电一条）—— 不再依赖「上一月抄过哪些表」，本月新增的表也会列出；
      2. **上期读数逐月向前回溯**：从上一月的抄表记录开始，按（租户名称, 类型）
         匹配；上一月没有就继续向前逐月找，直到匹配到**有值**的月份为止；
      3. **「抄表员」只是页眉标注**，不再是行过滤条件 —— 填一个系统里没人用过的
         名字，清单照常返回全部数据行，导出也不会再报 400。
    """
    today = datetime.now()
    selected = month or today.strftime("%Y-%m")

    # ---- 取数：租户清单 + 逐月回溯上期读数 ----
    rows = wd.build_handcopy_rows(selected, tenant_id, keyword)

    # ---- 统一排序（2026-11-18）：[类型] 拼音升序 → [表号] 升序，稳定 ----
    # 排序放在**分组之前**：分组时各组内部保持原序 → 组内仍是「类型→表号」有序；
    # 而排序结果只有这一份，浏览器打印视图与导出的 Excel 共用 → 行序必然一致。
    rows = sort_table_rows(rows)

    # 页眉信息：所选周期（本期）、抄表员、抄表日期（均可在打印页弹窗覆盖）
    try:
        period_label = datetime.strptime(selected, "%Y-%m").strftime("%Y年%m月")
    except ValueError:
        period_label = selected

    # 抄表员：**仅作页眉标注**。
    # 未填写时，回填历史上出现过的抄表人（纯展示用，不参与任何行过滤）。
    readers = []
    for r in rows:
        name = (r.get("reader") or "").strip()
        if name and name not in readers:
            readers.append(name)
    reader_label = (reader or "").strip() or ("、".join(readers) if readers else "")

    # 抄表日期：默认取【当前日期】。手抄单用于本期（所选月份）现场抄录，
    # 由抄表员在当日填写；历史记录里的 reading_date 只是历史读数日期，
    # 不等于本期抄表日期，故不作为默认值。可在打印页「抄表信息」弹窗内修改。
    date_label = today.strftime("%Y-%m-%d")

    items = [{
        "meter_no": r.get("meter_no") or "",
        "meter_type": r.get("meter_type") or "",
        "tenant_name": r.get("tenant_name") or "",
        "address": r.get("address") or "",
        "location": r.get("location") or "",
        # 逐月回溯到的那个月的「本期读数」= 本期记录的「上期读数」预填值
        "previous_reading": r.get("previous_reading"),
        "reading_date": str(r.get("reading_date") or "")[:10],
        "reader": r.get("reader") or "",
    } for r in rows]

    # ---- 产出前过滤：剔除「回溯无历史」的空行（2026-11-18）----
    # 上期读数为空 = 往回逐月都没找到**有值**的抄表记录。这类行在现场没有可参照的
    # 起始值，留在表里只会让打印页与导出的 Excel 显得空洞，徒增现场抄录的无用行。
    # 剔除后**序号仍然连续** —— 打印页与 Excel 的序号都是「按行累加」生成的
    # （rowHtml(++seq) / seq += 1），不是从原始行号推导，删行不会留下断号。
    # 判定用 `is None` 而非 falsy：上期读数 **0.0 是有效值**（如新表初装），
    # 用 falsy 会把这类行误删。
    total_before = len(items)
    items = [it for it in items if it["previous_reading"] is not None]
    dropped = total_before - len(items)

    # **分组 + 序号统一在后端完成**（打印页与 Excel 共用同一份行序与序号）：
    #   1) 按分组方式分组（address = 按楼栋/地址；order = 按抄表顺序）；
    #   2) 按分组顺序**展平**，序号 1..N 严格递增 —— 与表格实际写出顺序一致；
    #   3) 每个 item 带 group_title 标记，前端据此切块显示组标题（不再自行分组）。
    groups = _group_handcopy_items(items, group_by)
    flat = []
    for g in groups:
        for it in g["rows"]:
            it["group_title"] = g["title"]
            flat.append(it)
    for _i, _it in enumerate(flat, 1):
        _it["seq"] = _i
    items = flat

    # 「共 N 户」= 户主（tenant_name）去重计数（按**过滤后**的行统计）
    households = {(r.get("tenant_name") or "").strip() for r in items}
    households.discard("")
    total = len(households)

    # 清单为空时的原因（用于给出准确提示）
    if total_before == 0:
        empty_reason = "no_tenant"       # 一个在册租户都没有
    else:
        empty_reason = "no_history"      # 有租户，但全部回溯不到历史读数

    meta = {
        "period": selected,
        "period_label": period_label,
        "reader": reader_label,
        "reading_date": date_label,
        "date_default": today.strftime("%Y-%m-%d"),
        "total": total,
        "dropped": dropped,
        "empty_reason": empty_reason,
        "printed_at": today.strftime("%Y-%m-%d %H:%M"),
        "group_by": group_by,
        # 「上期读数」来源说明：逐月向前回溯（不再是固定「上一月」）
        "basis_month": _prev_month(selected),
        "basis_label": "往月回溯",
        "filter": {"month": month, "tenant_id": tenant_id, "keyword": keyword, "reader": reader},
    }
    return items, meta


@bp.route("/readings/handcopy")
@login_required
def handcopy_page():
    """制作手抄单：按当前筛选条件生成可直接打印的手抄单页面。
    不再自动调起 window.print()，打印需用户点击工具条「🖨 打印」按钮触发（避免每次开页都弹打印框）。

    取数口径（2026-11-17 重写）：
      - 清单以**在册租户**为源（`tenants.deactivated = 0`），每个租户名称提取两次
        （水表一条、电表一条）—— 本月新增的表也会出现在清单里；
      - 「上期读数」由历史抄表记录**逐月向前回溯**预填：从上一月开始按
        （租户名称, 类型）匹配，上一月没有就继续向前逐月找，直到匹配到有值的月份；
      - 「抄表员」**仅作页眉标注**，不参与取数与行过滤 —— 填一个无人使用的名字，
        清单照常有数据行，不会 0 行 / 400。

    筛选口径与列表页 / 导出抄表单一致：month（抄表周期）、tenant_id、keyword，
    额外支持 reader（抄表员标注）与 group（address=按楼栋/地址分组，order=按抄表顺序）。
    """
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    tenant_id = parse_int(request.args.get("tenant_id"))
    keyword = request.args.get("keyword", "")
    reader = (request.args.get("reader") or "").strip()
    group_by = request.args.get("group", "order")
    if group_by not in ("address", "order"):
        group_by = "order"

    items, meta = _build_handcopy_data(month, tenant_id, keyword, reader, group_by)
    return render_template("readings_handcopy.html", meta=meta, items=items)


@bp.route("/api/readings/handcopy/export", methods=["GET"])
@login_required
def api_handcopy_export():
    """把手抄单导出为 Excel：A4 纵向 / 列宽 / 字体 / 边框 / 合并单元格 与打印页一致。

    多页处理与打印页一致：按楼栋分组的组标题在每页重复（续页标注「（续）」），
    每页都重复页眉标题、抄表信息、表头与页脚。

    入参（2026-11-17 校准）：
      - month        抄表周期（必填，格式 YYYY-MM，非法直接 400）
      - tenant_id    租户筛选
      - keyword      租户名称 / 表编号 关键字
      - reader       **仅作页眉标注** —— 不参与取数、不参与行过滤，
                     填一个系统里没人用过的名字也照常导出，不会 400
      - group        order（按抄表顺序，默认）/ address（按楼栋·地址分组）
    """
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    tenant_id = parse_int(request.args.get("tenant_id"))
    keyword = request.args.get("keyword", "")
    reader = (request.args.get("reader") or "").strip()
    group_by = request.args.get("group", "order")
    if group_by not in ("address", "order"):
        group_by = "order"

    items, meta = _build_handcopy_data(month, tenant_id, keyword, reader, group_by)

    # 清单为空才导不出 —— 与抄表员无关。两种原因给不同提示：
    #   no_tenant  一个在册租户都没有
    #   no_history 有租户，但往回逐月都回溯不到有值的历史读数
    if not items:
        if meta.get("empty_reason") == "no_tenant":
            msg = "没有在册租户（deactivated=0），无法生成手抄单。"
        else:
            msg = ("所选周期往回逐月均未回溯到有值的历史读数，"
                   "没有可抄表的记录，无法生成手抄单。")
        return jsonify({"ok": False, "msg": msg}), 400

    from collections import OrderedDict
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter

    # ---- 1. 与 JS buildPages 同构的分页结果 ----
    # 分组复用统一函数 `_group_handcopy_items`（与 _build_handcopy_data 同一套语义）——
    # 不再在此处另写一份分组逻辑，避免与后端/前端三处实现漂移。
    ROWS_PER_PAGE = 24
    groups = _group_handcopy_items(items, group_by)

    title_cost = 1 if group_by == "address" else 0
    pages, cur, used = [], {"blocks": []}, 0

    def _new_page():
        nonlocal cur, used
        cur = {"blocks": []}
        pages.append(cur)
        used = 0

    _new_page()
    for g in groups:
        rest, first = list(g["rows"]), True
        while rest:
            avail = ROWS_PER_PAGE - used - title_cost
            if avail <= 0:
                _new_page()
                avail = ROWS_PER_PAGE - used - title_cost
            take, rest = rest[:avail], rest[avail:]
            isLastOfGroup = (len(rest) == 0)
            cur["blocks"].append({
                "title": (g["title"] + ("（续）" if not first else "")) if title_cost else "",
                "group_total": len(g["rows"]),
                "rows": take,
                # 仅按地址分组、整组未跨页时才显示「组小计」行（与打印页 JS 同语义）
                "hasGroupSummary": bool(title_cost) and isLastOfGroup and first,
            })
            used += title_cost + len(take)
            first = False
            if rest:
                _new_page()
    total_pages = max(len(pages), 1)

    # ---- 2. Excel 样式 / 列宽 / 页面设置 ----
    wb = Workbook()
    ws = wb.active
    ws.title = f"{meta['period_label']}水电费手抄单"[:31]   # Excel 工作表名上限 31 字符

    # 列宽「自适应」：起点为打印页 CSS 等比宽度，按列内最长内容（汉字按 1.8 倍宽估算）
    # 在最小/最大区间内裁剪，保证 A4 排版不溢出。
    base_widths = {"A": 6, "B": 17, "C": 15, "D": 6, "E": 12, "F": 14, "G": 9, "H": 13}
    min_widths = {"A": 5, "B": 12, "C": 10, "D": 5, "E": 11, "F": 11, "G": 7, "H": 11}
    max_widths = {"A": 7, "B": 26, "C": 22, "D": 7, "E": 18, "F": 16, "G": 12, "H": 22}

    def _display_width(s):
        """估算字符串在 Excel 中的显示宽度（汉字 1.8，普通字符 1）"""
        if s is None:
            return 0
        s = str(s)
        w = 0
        for ch in s:
            if '\u4e00' <= ch <= '\u9fff' or ch in '，；：（）【】《》、。':
                w += 1.8
            else:
                w += 1
        return int(w) + 1  # +1 留 cell 内边距

    col_widths = dict(base_widths)
    # 把每一页所有可能出现的值都参与列宽计算（避免后续换页才出现的极长值被裁掉）
    sample_seq = 0
    for _p in pages:
        for _b in _p["blocks"]:
            for _it in _b["rows"]:
                sample_seq = _it.get("seq") or (sample_seq + 1)
                # 序号（数字 + 2 字符 padding）+ 表号 + 户主 + 类型 + 上期读数（原始值）
                vals = [
                    sample_seq, _it.get("meter_no"), _it.get("tenant_name"),
                    _it.get("meter_type"), _it.get("previous_reading"),
                ]
                for ci, v in enumerate(vals, 1):
                    col_letter = get_column_letter(ci)
                    w = _display_width(v)
                    if w > col_widths[col_letter]:
                        col_widths[col_letter] = w
    # 考虑表头文字
    for ci, h in enumerate(["序号", "表号", "户主", "类型", "上期读数", "本期读数", "用量", "备注"], 1):
        col_letter = get_column_letter(ci)
        w = _display_width(h)
        if w > col_widths[col_letter]:
            col_widths[col_letter] = w
    # 应用最小/最大裁剪
    for col, w in col_widths.items():
        col_widths[col] = max(min_widths[col], min(w, max_widths[col]))
    for col, w in col_widths.items():
        ws.column_dimensions[col].width = w

    # 页面：A4 纵向、缩放到 1 页宽
    ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = 0.4
    ws.page_margins.right = 0.4
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5

    # 样式
    thin = Side(style="thin", color="333333")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left_a = Alignment(horizontal="left", vertical="center", wrap_text=True)
    right_a = Alignment(horizontal="right", vertical="center")
    title_font = Font(name="宋体", size=17, bold=True)
    meta_font = Font(name="宋体", size=10)
    thead_font = Font(name="宋体", size=11, bold=True)
    body_font = Font(name="宋体", size=10)
    num_font = Font(name="宋体", size=10)
    grp_font = Font(name="宋体", size=10, bold=True)
    sum_font = Font(name="宋体", size=10, bold=True)
    sum_total_font = Font(name="宋体", size=11, bold=True)
    foot_font = Font(name="宋体", size=9)
    thead_fill = PatternFill("solid", fgColor="F0F0F0")
    grp_fill = PatternFill("solid", fgColor="EEF2F7")
    sum_fill = PatternFill("solid", fgColor="D9D9D9")
    sum_total_fill = PatternFill("solid", fgColor="BFBFBF")
    HEADERS = ["序号", "表号", "户主", "类型", "上期读数", "本期读数", "用量", "备注"]
    COLS = len(HEADERS)

    def _fmt_num(v):
        if v is None or v == "":
            return ""
        try:
            n = float(v)
            if n.is_integer():
                return int(n)
            return round(n, 2)
        except (TypeError, ValueError):
            return v

    def _summarize(rows):
        """汇总：N 只 / 水 M 只 / 电 K 只（打印页 + Excel 共用语义）"""
        water = sum(1 for r in rows if r.get("meter_type") == "水")
        elec = sum(1 for r in rows if r.get("meter_type") == "电")
        return {"total": len(rows), "water": water, "elec": elec}

    # ---- 3. 按页写入 ----
    all_stats = _summarize(items)   # 全表水/电统计（用于最后一页的「总计」行）
    cur_row = 1
    seq = 0   # 跨页累计的全局序号
    for page_idx, page in enumerate(pages):
        # 页眉 h-title（合并 A:H）
        c = ws.cell(row=cur_row, column=1, value=f"{meta['period_label']}水电费手抄单")
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=COLS)
        c.font = title_font
        c.alignment = center
        ws.row_dimensions[cur_row].height = 28
        cur_row += 1

        # 页眉 h-meta（合并 A:H）
        meta_text = (f"抄表周期：{meta['period']}    "
                     f"抄表员：{meta['reader'] or '—'}    "
                     f"抄表日期：{meta['reading_date']}    "
                     f"共 {meta['total']} 户")
        c = ws.cell(row=cur_row, column=1, value=meta_text)
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=COLS)
        c.font = meta_font
        c.alignment = left_a
        ws.row_dimensions[cur_row].height = 18
        cur_row += 1

        # 空行
        ws.row_dimensions[cur_row].height = 6
        cur_row += 1

        # 表头：仅首个 page 写一次，后续 page 由 Excel「打印标题行」自动重复（用户视角）
        if page_idx == 0:
            for ci, h in enumerate(HEADERS, 1):
                cell = ws.cell(row=cur_row, column=ci, value=h)
                cell.font = thead_font
                cell.alignment = center
                cell.border = border
                cell.fill = thead_fill
            ws.row_dimensions[cur_row].height = 20
            cur_row += 1

        # 明细（含分组行 / 组小计行）
        page_row_count = 0  # 本页累计行数（用于本页小计）
        page_water = 0
        page_elec = 0
        for block in page["blocks"]:
            if block["title"]:
                # 分组标题：合并 A:H，浅蓝底加粗
                c = ws.cell(row=cur_row, column=1,
                            value=f"{block['title']}（{block['group_total']} 只）")
                ws.merge_cells(start_row=cur_row, start_column=1,
                               end_row=cur_row, end_column=COLS)
                c.font = grp_font
                c.alignment = left_a
                c.fill = grp_fill
                c.border = border
                ws.row_dimensions[cur_row].height = 18
                cur_row += 1
            for it in block["rows"]:
                # 序号取**后端统一编号**（it.seq，1..N 跨页连续）——
                # 与打印页共用同一份 seq，两处不会各算一遍而错位。
                seq = it.get("seq")
                if seq is None:          # 兜底：理论上不会发生（后端必给 seq）
                    seq += 1
                page_row_count += 1
                if it.get("meter_type") == "水":
                    page_water += 1
                elif it.get("meter_type") == "电":
                    page_elec += 1
                vals = [
                    (seq, center),
                    (it["meter_no"], center),
                    (it["tenant_name"], left_a),
                    (it["meter_type"], center),
                    (_fmt_num(it["previous_reading"]), right_a),
                    # 本期读数 / 用量 / 备注 三列不预填任何字符（含"'"），由抄表员现场手写
                    (None, center),
                    (None, center),
                    (None, center),
                ]
                for ci, (v, al) in enumerate(vals, 1):
                    cell = ws.cell(row=cur_row, column=ci, value=v)
                    cell.font = num_font if ci == 5 else body_font  # 上期读数略重
                    cell.alignment = al
                    cell.border = border
                    if ci == 5 and isinstance(v, (int, float)):
                        # 数据格式：上期读数千分位显示
                        cell.number_format = '#,##0'
                ws.row_dimensions[cur_row].height = 18
                cur_row += 1
            if block.get("hasGroupSummary"):
                # 组小计行（按地址分组且整组未跨页时）：合并 A:H
                gs = _summarize(block["rows"])
                c = ws.cell(row=cur_row, column=1,
                            value=f"组小计    {gs['total']} 只    水 {gs['water']} 只    电 {gs['elec']} 只")
                ws.merge_cells(start_row=cur_row, start_column=1,
                               end_row=cur_row, end_column=COLS)
                c.font = sum_font
                c.alignment = left_a
                c.fill = sum_fill
                c.border = border
                ws.row_dimensions[cur_row].height = 18
                cur_row += 1

        # 本页 foot 之前：最后页升级为「总计」（用全表统计），其余为「本页小计」
        if page_idx == total_pages - 1:
            s_text = f"总计    共 {meta['total']} 户    水 {all_stats['water']} 只    电 {all_stats['elec']} 只"
            s_font_use = sum_total_font
            s_fill_use = sum_total_fill
        else:
            s_text = f"本页小计    {page_row_count} 只    水 {page_water} 只    电 {page_elec} 只"
            s_font_use = sum_font
            s_fill_use = sum_fill
        c = ws.cell(row=cur_row, column=1, value=s_text)
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=COLS)
        c.font = s_font_use
        c.alignment = left_a
        c.fill = s_fill_use
        c.border = border
        ws.row_dimensions[cur_row].height = 20 if page_idx == total_pages - 1 else 18
        cur_row += 1

        # 页脚（每页都有）
        c1 = ws.cell(row=cur_row, column=1, value=f"制表时间：{meta['printed_at']}")
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=3)
        c2 = ws.cell(row=cur_row, column=4, value=f"第 {page_idx + 1} 页 / 共 {total_pages} 页")
        ws.merge_cells(start_row=cur_row, start_column=4, end_row=cur_row, end_column=5)
        c3 = ws.cell(row=cur_row, column=6, value="抄表员签字：____________")
        ws.merge_cells(start_row=cur_row, start_column=6, end_row=cur_row, end_column=COLS)
        for col in range(1, COLS + 1):
            cell = ws.cell(row=cur_row, column=col)
            cell.font = foot_font
            cell.alignment = center if col != 1 else left_a
        ws.row_dimensions[cur_row].height = 16
        cur_row += 1

        # 注意：不再写页间空行/分隔，让数据行按顺序连续填入（用户要求）

    # ---- 4. 保存到 exports 目录并返回 ----
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    export_dir = os.path.join(project_root, "exports")
    os.makedirs(export_dir, exist_ok=True)

    safe_period = _safe_filename_part(meta["period_label"] or meta["period"] or "手抄单")
    # 2026-11-17：时间戳精确到**秒**并在同名时追加序号 —— 原先只精确到分钟，
    # 同一分钟内的两次导出会写到同一个文件名：单进程直接覆盖旧文件，
    # **并发**（两个请求同时导出）则一方写文件、另一方读文件 → PermissionError
    # → 整个导出接口 500。这里保证「绝不覆盖已有文件」。
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"手抄单_{safe_period}_{stamp}.xlsx"
    full_path = os.path.join(export_dir, filename)
    seq = 1
    while os.path.exists(full_path):
        filename = f"手抄单_{safe_period}_{stamp}_{seq}.xlsx"
        full_path = os.path.join(export_dir, filename)
        seq += 1

    _sanitize_workbook(wb)

    # 落盘失败（例如另一个进程正占用同名文件）**不能**让整个导出 500 ——
    # 退回到「不落盘，直接返回内存里的内容」，导出功能照常可用。
    saved_to_disk = False
    try:
        wb.save(full_path)
        saved_to_disk = True
    except OSError:
        try:
            buf_fallback = io.BytesIO()
            wb.save(buf_fallback)
            buf_fallback.seek(0)
            buf = buf_fallback
        except Exception:
            pass

    # 本地 Windows 下：保存后用默认程序（Excel）打开该文件
    opened = False
    if saved_to_disk:
        try:
            # 2026-11-18：加开关 WATER_NO_AUTO_OPEN —— 自动化测试里每次导出都会
            # 真的拉起一个 Excel 实例（进程堆积 + 生成 ~$ 锁文件 + 文件被占用删不掉）。
            # 设该环境变量即跳过自动打开，仅返回文件。
            if os.name == "nt" and not os.environ.get("WATER_NO_AUTO_OPEN"):
                os.startfile(full_path)  # type: ignore[attr-defined]
                opened = True
        except Exception:
            opened = False

    if not saved_to_disk:
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
    else:
        buf = io.BytesIO()
        with open(full_path, "rb") as f:
            buf.write(f.read())
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )



