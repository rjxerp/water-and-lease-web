# -*- coding: utf-8 -*-
"""收费管理 API（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""
import io
from datetime import datetime

from flask import Blueprint, request, jsonify, send_file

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
    get_cjk_font,
    normalize_month,
    bad_request,
)

from core.excel_export import (new_sheet, write_title, write_blank_row, write_header,
                               write_rows, set_column_widths, xlsx_response,
                               HEADER_FILL_BLUE)

bp = Blueprint("payments", __name__)

# ============ 收费 API ============

@bp.route("/api/payments")
@login_required
def api_payments():
    charge_id = request.args.get("charge_id", "")
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    kw = request.args.get("keyword", "")
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total = wd.list_payments(parse_int(charge_id), month, kw, page=page, size=size)
    stats = wd.payment_stats(month, kw)
    return jsonify({"ok": True, "data": rows, "total": total,
                    **pagination_meta(page, size, total), "stats": stats})


@bp.route("/api/payments", methods=["POST"])
@login_required
@admin_required
def api_payment_create():
    d = json_or_form()
    # 收费人缺省时记录当前登录用户（与批量收费一致），避免欠费管理等入口漏传导致收费人为空
    if hasattr(d, "get") and not str(d.get("payer") or "").strip():
        if not isinstance(d, dict):
            d = dict(d)
        d["payer"] = current_username()
    ok, msg, pid = wd.create_payment(d)
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    wd.log_operation(current_username(), "收费", f"收费 {d.get('amount')} 元（费用 #{d.get('charge_id')}）", "payments", pid)
    return jsonify({"ok": True, "id": pid})


@bp.route("/api/payments/<int:pid>", methods=["DELETE"])
@login_required
@admin_required
def api_payment_delete(pid):
    ok, msg = wd.delete_payment(pid)
    if ok:
        wd.log_operation(current_username(), "删除", f"删除收费 #{pid}", "payments", pid)
    return jsonify({"ok": ok, "msg": msg})


def _rmb_upper(amount):
    """金额转中文大写（万元内）"""
    units = ["", "拾", "佰", "仟"]
    bigs = ["零", "壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖"]
    amount = round(float(amount), 2)
    integer = int(amount)
    frac = int(round((amount - integer) * 100))
    if integer == 0 and frac == 0:
        return "零元整"
    result = ""
    if integer > 0:
        sections = []
        n = integer
        while n:
            sections.append(n % 10000)
            n //= 10000
        section_units = ["", "万", "亿"]
        for idx in range(len(sections) - 1, -1, -1):
            sec = sections[idx]
            if sec == 0:
                continue
            sec_str = ""
            zero_flag = False
            pos = 0
            while sec:
                digit = sec % 10
                if digit == 0:
                    if sec_str and not zero_flag:
                        sec_str = "零" + sec_str
                        zero_flag = True
                else:
                    sec_str = bigs[digit] + units[pos] + sec_str
                    zero_flag = False
                sec //= 10
                pos += 1
            result += sec_str + section_units[idx]
        result += "元"
    if frac > 0:
        jiao = frac // 10
        fen = frac % 10
        if jiao > 0:
            result += bigs[jiao] + "角"
        if fen > 0:
            if jiao == 0:
                result += "零"
            result += bigs[fen] + "分"
    else:
        result += "整"
    return result


@bp.route("/api/payments/<int:pid>/receipt", methods=["GET"])
@login_required
def api_payment_receipt(pid):
    """生成收费凭证 PDF（与桌面版收费凭证一致，含金额大写与收款单位落款）"""
    data = wd.get_payment_receipt_data(pid)
    if not data:
        return jsonify({"ok": False, "msg": "收费记录不存在"}), 404
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas

        cjk = get_cjk_font()
        if not cjk:
            return jsonify({"ok": False, "msg": "未找到中文字体，无法生成凭证"}), 500
        font_bold = font_regular = cjk

        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=A4)
        width, height = A4

        # 标题
        c.setFont(font_bold, 18)
        c.drawCentredString(width / 2, height - 55, "收 费 凭 证")
        # 收据编号
        c.setFont(font_regular, 10)
        c.drawRightString(width - 60, height - 55,
                          f"编号：{data['id']}-{datetime.now().strftime('%Y%m%d%H%M%S')}")
        c.line(55, height - 65, width - 55, height - 65)

        # 内容
        y = height - 105
        c.setFont(font_regular, 12)
        lines = [
            ("租户名称", data["tenant_name"]),
            ("租户类型", data["tenant_type"]),
            ("费用月份", data["charge_month"]),
            ("收费日期", data["payment_date"]),
            ("应收费用", f"{data['total_charge']:.2f} 元"),
            ("本次实收", f"{data['amount']:.2f} 元"),
            ("大写金额", _rmb_upper(data["amount"])),
            ("收费方式", data["payment_method"]),
            ("收费人", data["payer"] or "—"),
            ("备注", data["notes"] or "—"),
        ]
        for label, value in lines:
            c.setFont(font_bold, 12)
            c.drawString(80, y, label)
            c.setFont(font_regular, 12)
            c.drawString(190, y, value)
            y -= 28

        y -= 20
        c.line(55, y, width - 55, y)

        # 底部信息
        y -= 35
        c.setFont(font_regular, 11)
        c.drawString(80, y, "收款单位：邵阳综合贸易总公司")
        c.drawRightString(width - 60, y, f"经办人：____________")
        y -= 45
        c.setFont(font_regular, 10)
        c.drawString(80, y, "本凭证为系统生成的电子收费凭证，加盖公章后生效。")
        c.drawString(80, y - 18, f"生成时间：{data['generate_time']}")

        c.save()
        buf.seek(0)
        # B1：净化租户名中的文件系统非法字符（/ \ : * ? " < > |），避免下载名含非法字符导致报错
        tname = _safe_filename_part(data.get("tenant_name"))
        fname = f"收费凭证_{tname}_{data['charge_month'].replace('-', '')}_{pid}.pdf"
        return send_file(buf, as_attachment=True, download_name=fname,
                         mimetype="application/pdf")
    except Exception as e:
        return jsonify({"ok": False, "msg": f"生成凭证失败: {e}"}), 500



@bp.route("/api/payments/batch", methods=["POST"])
@login_required
@admin_required
def api_payments_batch():
    """批量收费（欠费管理一键收款）

    入参：items（必填）+ payment_date（可选，欠费管理「收费日期」窗口录入/选择的收款日期）。
    收费日期先整体校验一次，格式或日期不合法则整批拒绝并返回明确原因；
    合法则归一化后统一写入每条收费记录的 payment_date（即关联数据表的「收费日期」列）。
    """
    d = json_or_form()
    items = d.get("items", []) if hasattr(d, "get") else []
    if not items:
        return jsonify({"ok": False, "msg": "没有选择要收费的记录"})
    # 契约：显式带上 payment_date 字段就必须通过校验（哪怕传空串 —— 不能静默当作"没传"而回退成当天）；
    #       完全不带该字段时才退回旧行为（每条各自取日期，缺省当天）。
    has_date_field = hasattr(d, "get") and "payment_date" in d
    batch_date = ""
    if has_date_field:
        ok_date, msg_or_date = wd.validate_payment_date(d.get("payment_date"))
        if not ok_date:
            return jsonify({"ok": False, "msg": msg_or_date})
        batch_date = msg_or_date
    payer = current_username()
    for it in items:
        if isinstance(it, dict):
            it["payer"] = payer
    created, failed = wd.create_payment_batch(items, batch_date or None)
    if created:
        wd.log_operation(current_username(), "批量收费",
                         f"批量收费 {created} 条（欠费管理，收费日期 {batch_date or '当天'}）", "payments")
    return jsonify({"ok": True, "created": created, "failed": failed,
                    "payment_date": batch_date or None})


@bp.route("/api/payments/batch-delete", methods=["POST"])
@login_required
@admin_required
def api_payments_batch_delete():
    """批量删除收费记录（收费管理页勾选后一键删除）"""
    ids = (request.get_json(silent=True) or {}).get("ids", [])
    # 规范化：仅保留正整数 id，剔除非法输入
    ids = [int(i) for i in ids if str(i).strip().isdigit()]
    if not ids:
        return jsonify({"ok": False, "msg": "没有选择要删除的记录"})
    deleted, failed = wd.delete_payments_batch(ids)
    if deleted:
        wd.log_operation(current_username(), "批量删除", f"批量删除收费 {deleted} 条", "payments")
    return jsonify({"ok": True, "deleted": deleted, "failed": failed})


@bp.route("/api/payments/export", methods=["GET"])
@login_required
def api_payments_export():
    """导出收费表 Excel（带样式，与桌面版一致）"""
    month, err = normalize_month(request.args.get("month"))
    if err:
        return bad_request(err)
    rows, _ = wd.list_payments(month=month)
    wb, ws = new_sheet("收费记录")
    write_title(ws, f"收费明细表（{month}）" if month else "收费明细表", "I", height=28)
    write_blank_row(ws)
    write_header(ws, ["序号", "费用月份", "收费日期", "租户名称", "金额(元)", "收费方式",
                      "收费人", "备注", "结算日期"], fill=HEADER_FILL_BLUE)
    write_rows(ws, ([i, r["charge_month"], r["payment_date"], r["tenant_name"],
                     r["amount"], r["payment_method"], r["payer"], r["notes"],
                     r["settle_date"] or "-"] for i, r in enumerate(rows, 1)))
    set_column_widths(ws, [6, 10, 12, 16, 12, 10, 12, 20, 12])
    return xlsx_response(wb, f"收费明细表_{month or '全部'}.xlsx")

