# -*- coding: utf-8 -*-
"""费用管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""
import os
from datetime import datetime

from flask import Blueprint, request, jsonify, current_app

from core import web_data as wd
from core.helpers import (
    login_required,
    admin_required,
    current_username,
    json_or_form,
    parse_int,
    parse_pagination,
    pagination_meta,
    _safe_filename_part,
    _sanitize_workbook,
    BASE_DIR,
    normalize_month,
    bad_request,
)

from core.excel_export import (new_sheet, write_title, write_blank_row, write_header,
                               write_rows, set_column_widths, xlsx_response,
                               HEADER_FILL_BLUE)

bp = Blueprint("charges", __name__)

# ============ 费用 API ============

@bp.route("/api/charges")
@login_required
def api_charges():
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    status = request.args.get("status", "")
    tenant_id = request.args.get("tenant_id", "")
    kw = request.args.get("keyword", "")
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    tid = parse_int(tenant_id)
    rows, total = wd.list_charges(month, status, tid, kw, page=page, size=size)
    stats = wd.charge_stats(month, status, tid, kw)
    return jsonify({"ok": True, "data": rows, "total": total,
                    **pagination_meta(page, size, total), "stats": stats})


@bp.route("/api/charges/calculate", methods=["POST"])
@login_required
@admin_required
def api_charges_calculate():
    d = json_or_form()
    month, err = normalize_month(d.get("month"), allow_empty=False)
    if err:
        return bad_request(err)
    result = wd.calculate_monthly_charges(month)
    wd.log_operation(current_username(), "计算", f"计算 {month} 月费用：新增{result['added']} 更新{result['updated']}", "charges")
    return jsonify({"ok": True, **result})


@bp.route("/api/charges/<int:cid>", methods=["DELETE"])
@login_required
@admin_required
def api_charge_delete(cid):
    ok, msg = wd.delete_charge(cid)
    if ok:
        wd.log_operation(current_username(), "删除", f"删除费用 #{cid}", "charges", cid)
    return jsonify({"ok": ok, "msg": msg})


@bp.route("/api/charges/<int:cid>/detail")
@login_required
def api_charge_detail(cid):
    charge = wd.get_charge_detail(cid)
    if not charge:
        return jsonify({"ok": False, "msg": "费用不存在"})
    return jsonify({"ok": True, "data": charge})


@bp.route("/api/charges/batch-delete", methods=["POST"])
@login_required
@admin_required
def api_charges_batch_delete():
    ids = (request.get_json(silent=True) or {}).get("ids", [])
    blocked = []
    deleted = 0
    for cid in ids:
        ok, msg = wd.delete_charge(cid)
        if ok:
            deleted += 1
        else:
            blocked.append(msg)
    if deleted:
        wd.log_operation(current_username(), "批量删除", f"批量删除费用 {deleted} 条", "charges")
    return jsonify({"ok": True, "deleted": deleted, "blocked": blocked})


@bp.route("/api/charges/export", methods=["GET"])
@login_required
def api_charges_export():
    """导出费用表 Excel（带样式：标题/边框/居中）"""
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    rows, _ = wd.list_charges(month)
    wb, ws = new_sheet("水电费用")
    write_title(ws, f"水电费用表（{month}）" if month else "水电费用表", "M", height=28)
    write_blank_row(ws)
    write_header(ws, ["序号", "租户名称", "租户类型", "用水量(吨)", "水单价", "水费",
                      "用电量(度)", "电单价", "电费", "总费用(元)", "状态", "收费日期", "结算日期"],
                  fill=HEADER_FILL_BLUE)
    write_rows(ws, ([i, r["tenant_name"], r["tenant_type"], r["water_usage"], r["water_price"],
                     r["water_charge"], r["electricity_usage"], r["electricity_price"],
                     r["electricity_charge"], r["total_charge"], r["status"],
                     r["charge_date"] or "-", r["settle_date"] or "-"]
                    for i, r in enumerate(rows, 1)))
    set_column_widths(ws, [6, 16, 10, 12, 8, 10, 12, 8, 10, 12, 10, 12, 12])
    return xlsx_response(wb, f"水电费用表_{month or '全部'}.xlsx")


# ---- 「制作收款表」的版式定义：严格对齐参考文件《水电费收款表-2026-09.xlsx》 ----
# 表头列顺序（共 12 列 A~L）：序号 / 租户名称 / 租户类型 / 用水量 / 水单价 / 水费 /
#                             上次读数 / 当前读数 / 用电量 / 电单价 / 电费 / 总费用
RECEIPT_HEADERS = ["序号", "租户名称", "租户类型", "用水量(吨)", "水单价", "水费",
                   "上次读数", "当前读数", "用电量(度)", "电单价", "电费", "总费用(元)"]
# 列宽（与参考文件 <cols> 定义逐项一致；F/G/H 三列同为 10）
RECEIPT_COL_WIDTHS = [6.0, 20.7833333333333, 12.6416666666667, 14.6416666666667,
                      10.6416666666667, 10.0, 10.0, 10.0, 14.0166666666667,
                      10.1416666666667, 10.0, 18.0416666666667]
# 参与求和的列（合计行）：用水量 D、水费 F、用电量 I、电费 K、总费用 L；
# 单价列 E/J、读数列 G/H 留空（与参考文件一致）
RECEIPT_SUM_COLS = (4, 6, 9, 11, 12)
RECEIPT_SHEET_TITLE = "水电费收款表"   # 工作表名（与参考文件一致）
RECEIPT_HEAD_FILL = "FFDDEBF7"   # 表头/合计行的浅蓝底色（含 FF 不透明通道，与参考一致）
RECEIPT_FONT_NAME = "宋体"        # 参考文件全表字体


def _num(v):
    """整数值的浮点量（如 189.0）转为 int，使单元格数值与参考文件完全一致；
    非整数（如单价 1.1）原样保留。"""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _build_receipt_workbook(rows, month, readings=None):
    """按参考样式构建收款表工作簿（不涉及保存与打开，便于复用/测试）。

    readings: 可选，{tenant_id: {"previous": 上次读数, "current": 当前读数}}（见
              web_data.list_charge_readings）；缺省时「上次读数/当前读数」两列留空。

    版式还原要点（与参考文件《水电费收款表-2026-09.xlsx》逐项对齐）：
      第1行 标题（A1:L1 合并、宋体16加粗居中、行高28）
      第2行 空行（行高5，用于拉开标题与表头间距）
      第3行 表头（12 列、宋体12加粗居中、浅蓝底 DDEBF7、细边框、行高23）
      第4行起 数据行（每户一行、宋体11居中、细边框、行高23）
      末行 合计（A:C 合并、浅蓝底加粗、水量/水费/电量/电费/总费用 SUM 求和、行高23）
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = RECEIPT_SHEET_TITLE
    # 工作表默认列宽/行高，与参考文件 <sheetFormatPr> 一致
    ws.sheet_format.defaultColWidth = 9
    ws.sheet_format.defaultRowHeight = 13.5
    body_font = Font(name=RECEIPT_FONT_NAME, size=11)
    # 把工作簿默认字体（字体表索引 0，即所有未显式设字体的单元格）也改成宋体 11，
    # 与参考文件一致（影响占位行/合并区域等无内容单元格的字体元信息）。
    try:
        wb._fonts[0] = body_font  # type: ignore[attr-defined]
    except Exception as e:
        # 这里动的是 openpyxl 的私有属性（_fonts），一旦库版本变化就会失败，
        # 后果是导出的"默认字体"与参考样式不一致（之前为对齐版式排查了很久的那类问题）。
        # 因此不能静默，必须留下线索。
        current_app.logger.warning("设置收款表默认字体失败（导出样式可能与参考不一致）: %s", e)

    thin = Side(style="thin")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    title_font = Font(name=RECEIPT_FONT_NAME, bold=True, size=16)   # 标题
    head_font = Font(name=RECEIPT_FONT_NAME, bold=True, size=12)    # 表头 / 合计
    center = Alignment(horizontal="center", vertical="center")
    head_fill = PatternFill("solid", fgColor=RECEIPT_HEAD_FILL)

    ncol = len(RECEIPT_HEADERS)

    # ---- 第1行：标题（跨整行合并居中） ----
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    c = ws.cell(row=1, column=1, value=f"水电费收款表（{month}）")
    c.font = title_font
    c.alignment = center
    ws.row_dimensions[1].height = 28

    # ---- 第2行：空行（仅设行高与字体，不加边框底色） ----
    for ci in range(1, ncol + 1):
        c = ws.cell(row=2, column=ci)
        c.font = body_font
    ws.row_dimensions[2].height = 5

    # ---- 第3行：表头 ----
    for ci, h in enumerate(RECEIPT_HEADERS, 1):
        c = ws.cell(row=3, column=ci, value=h)
        c.font = head_font
        c.fill = head_fill
        c.alignment = center
        c.border = border
    ws.row_dimensions[3].height = 23

    # ---- 第4行起：数据行（一户一行） ----
    r = 4
    readings = readings or {}
    for i, x in enumerate(rows, 1):
        # 上次读数/当前读数取自该租户当月的电表抄表记录；无记录时留空（None），
        # 单元格仍保留边框与居中样式，不出现断格。
        rd = readings.get(x.get("tenant_id")) or {}
        vals = [i, x["tenant_name"], x["tenant_type"],
                _num(x["water_usage"]), _num(x["water_price"]), _num(x["water_charge"]),
                _num(rd.get("previous")), _num(rd.get("current")),
                _num(x["electricity_usage"]), _num(x["electricity_price"]),
                _num(x["electricity_charge"]), _num(x["total_charge"])]
        for ci, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=ci, value=v)
            c.font = body_font
            c.alignment = center
            c.border = border
        ws.row_dimensions[r].height = 23
        r += 1

    # 公式注入防护（安全 S6）：先净化数据区字符串，再写合计行 SUM 公式，
    # 否则以 "=" 开头的公式会被 _sanitize_workbook 前缀单引号变成文本。
    _sanitize_workbook(wb)

    # ---- 末行：合计 ----
    last_data_row = r - 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
    for ci in range(1, ncol + 1):
        c = ws.cell(row=r, column=ci)
        c.font = head_font
        c.fill = head_fill
        c.alignment = center
        c.border = border
    ws.cell(row=r, column=1, value="合计")
    for ci in RECEIPT_SUM_COLS:
        col = get_column_letter(ci)
        ws.cell(row=r, column=ci, value=f"=SUM({col}4:{col}{last_data_row})")
    ws.row_dimensions[r].height = 23

    # ---- 列宽 ----
    for ci, w in enumerate(RECEIPT_COL_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(ci)].width = w

    return wb


@bp.route("/api/charges/receipt", methods=["POST"])
@login_required
@admin_required
def api_charges_receipt():
    """制作收款表：按参考样式生成 Excel，保存到项目 exports 目录，并在本机自动用 Excel 打开。

    入参：month（费用所属月份，形如 2026-09）；缺省时按当前月份生成。
    出参：{ok, file, path, opened, msg}
    """
    d = json_or_form()
    month, err = normalize_month(d.get("month"))
    if err:
        return bad_request(err)
    if not month:
        month = datetime.now().strftime("%Y-%m")

    rows, _ = wd.list_charges(month)
    if not rows:
        return jsonify({"ok": False,
                        "msg": f"{month} 月暂无费用数据，请先点击「计算当月费用」或核对费用月份"})

    # 电表起止读数（列「上次读数 / 当前读数」），口径同费用计算
    readings = wd.list_charge_readings(month)
    wb = _build_receipt_workbook(rows, month, readings)

    # 保存到项目 exports 目录（不存在则自动创建）
    export_dir = os.path.join(BASE_DIR, "exports")
    os.makedirs(export_dir, exist_ok=True)
    safe_month = _safe_filename_part(month)
    filename = f"水电费收款表-{safe_month}.xlsx"
    full_path = os.path.join(export_dir, filename)
    try:
        wb.save(full_path)
    except PermissionError:
        # 同名文件正被 Excel 占用：退化为带时间戳的文件名，保证生成动作不失败
        filename = f"水电费收款表-{safe_month}_{datetime.now():%H%M%S}.xlsx"
        full_path = os.path.join(export_dir, filename)
        wb.save(full_path)

    # 本地 Windows：保存后用默认程序（Excel）自动打开，供用户直接浏览
    opened = False
    try:
        # 2026-11-18：同上 —— 自动化测试时用 WATER_NO_AUTO_OPEN 跳过自动打开 Excel
        if os.name == "nt" and not os.environ.get("WATER_NO_AUTO_OPEN"):
            os.startfile(full_path)  # type: ignore[attr-defined]
            opened = True
    except Exception:
        opened = False

    wd.log_operation(current_username(), "制作收款表",
                     f"生成 {month} 收款表：{filename}（{len(rows)} 户）", "charges")
    return jsonify({
        "ok": True, "file": filename, "path": full_path, "opened": opened,
        "msg": f"{month} 收款表已生成并保存到 exports 目录：{filename}" + ("，已自动打开" if opened else ""),
    })


