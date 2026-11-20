# -*- coding: utf-8 -*-
"""管理 API：仪表盘/用户/设置/备份/日志（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""
import os
from datetime import datetime

from flask import Blueprint, request, session, jsonify

from core import web_data as wd
from core.helpers import (
    login_required,
    admin_required,
    current_username,
    json_or_form,
    parse_pagination,
    pagination_meta,
    _money,
)

bp = Blueprint("admin", __name__)

# ============ 仪表盘 API ============

@bp.route("/api/dashboard")
@login_required
def api_dashboard():
    today = datetime.now()
    this_month = today.strftime("%Y-%m")
    # P5：SQL 聚合取数，替代全量拉取租户/表/费用/收款后在 Python 计算
    st = wd.get_dashboard_stats()
    by_month = st["by_month"]

    cur = by_month.get(this_month, {"total": 0, "paid": 0, "count": 0})
    month_total = _money(cur["total"])
    month_paid = _money(cur["paid"])
    month_unpaid = _money(month_total - month_paid)

    # 近12个月收费趋势
    months = []
    y, m = today.year, today.month
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    months.reverse()
    trend = []
    we_trend = []
    we = st["we_by_month"]
    for ym in months:
        v = by_month.get(ym, {"total": 0, "paid": 0, "count": 0})
        trend.append({
            "month": ym,
            "total": _money(v["total"]),
            "paid": _money(v["paid"]),
            "count": v["count"],
        })
        w = we.get(ym, {"water": 0, "electric": 0})
        we_trend.append({
            "month": ym,
            "water": _money(w["water"]),
            "electric": _money(w["electric"]),
        })

    return jsonify({
        "ok": True,
        "tenant_count": st["tenant_count"],
        "active_tenant_count": st["active_tenant_count"],
        "meter_count": st["meter_count"],
        "charge_count": st["charge_count"],
        "this_month": this_month,
        "month_total": month_total,
        "month_paid": month_paid,
        "month_unpaid": month_unpaid,
        "trend": trend,
        "we_trend": we_trend,
        "we_tenant": [
            {"name": x["name"], "water": _money(x["water"]), "electric": _money(x["electric"])}
            for x in st["we_by_tenant"]
        ],
        "last_backup": wd.get_settings().get("last_backup_time", ""),
    })



# ============ 用户 API ============

@bp.route("/api/users")
@login_required
@admin_required
def api_users():
    page, size = parse_pagination(request.args.get("page"), request.args.get("size"))
    rows, total = wd.list_users(page=page, size=size)
    return jsonify({"ok": True, "data": rows, "total": total, **pagination_meta(page, size, total)})


@bp.route("/api/users", methods=["POST"])
@login_required
@admin_required
def api_user_create():
    d = json_or_form()
    username = (d.get("username") or "").strip()
    password = d.get("password") or ""
    if not username or not password:
        return jsonify({"ok": False, "msg": "用户名和密码不能为空"})
    # 复用数据层的统一密码策略（Task #18），避免"页面 4 位、数据层 8 位"两套口径
    try:
        wd.check_password(password)
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    try:
        uid = wd.create_user(username, password, d.get("role", "抄表员"), d.get("status", "启用"))
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    if uid is None:
        return jsonify({"ok": False, "msg": "用户名已存在"})
    wd.log_operation(current_username(), "新增", f"新增用户: {username}", "users", uid)
    return jsonify({"ok": True, "id": uid})


@bp.route("/api/users/<int:uid>", methods=["PUT"])
@login_required
@admin_required
def api_user_update(uid):
    d = json_or_form()
    try:
        wd.update_user(uid, d.get("role", "抄表员"), d.get("status", "启用"))
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    wd.log_operation(current_username(), "修改", f"修改用户 #{uid}", "users", uid)
    return jsonify({"ok": True})


@bp.route("/api/users/<int:uid>/password", methods=["POST"])
@login_required
@admin_required
def api_user_password(uid):
    d = json_or_form()
    pwd = d.get("password") or ""
    try:
        wd.check_password(pwd, "新密码")
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    wd.reset_password(uid, pwd)
    wd.log_operation(current_username(), "重置密码", f"重置用户 #{uid} 密码", "users", uid)
    return jsonify({"ok": True})


@bp.route("/api/users/<int:uid>", methods=["DELETE"])
@login_required
@admin_required
def api_user_delete(uid):
    if uid == session.get("user", {}).get("id"):
        return jsonify({"ok": False, "msg": "不能删除当前登录用户"})
    wd.delete_user(uid)
    wd.log_operation(current_username(), "删除", f"删除用户 #{uid}", "users", uid)
    return jsonify({"ok": True})


@bp.route("/api/profile/password", methods=["POST"])
@login_required
def api_profile_password():
    """修改当前登录用户自己的密码（需校验原密码）。

    新增于 2026-10-01（第一批）：系统原本只有「管理员重置他人密码」，
    没有自助改密入口；配合仪表盘的弱口令警告条，普通用户必须能自己改密。

    B-3（2026-11-20）：改密成功后**当前会话立即失效** ——
    口令指纹随密码一起变了，旧会话留着就等于给了别人一把"不用输密码"的钥匙。
    这里主动清空会话（由 /api/profile/password 返回 relogin 标志，
    前端据此跳登录页），与会话校验层的自动失效机制形成双保险。
    """
    d = json_or_form()
    old = d.get("old_password") or ""
    new = d.get("new_password") or ""
    confirm = d.get("confirm_password")
    username = (session.get("user") or {}).get("username", "")

    if confirm is not None and confirm != new:
        return jsonify({"ok": False, "msg": "两次输入的新密码不一致"})

    ok, msg = wd.change_own_password(username, old, new)
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    # 改密 = 凭据已变 → 旧会话（含当前这个）一律作废
    session.clear()
    wd.log_operation(username, "修改密码", "用户修改了本人登录密码")
    return jsonify({"ok": True, "msg": "密码修改成功，请重新登录", "relogin": True})


# ============ 设置 API ============

# 允许下发到前端的设置项白名单（2026-10-01 安全加固 · 第一批）。
# 此前 /api/settings 直接返回整个 config.json，其中的 secret_key 是 Flask 的会话签名密钥，
# 拿到它就能离线伪造任意用户的会话 Cookie 完全接管系统（已在评测中实测复现）。
# 采用白名单而非「剔除 secret_key」，新增敏感配置项时不会因为忘记加黑名单而再次泄露。
PUBLIC_SETTING_KEYS = (
    "default_reading_day",
    "date_format",
    "max_usage_difference",
    "auto_backup_days",
    "last_backup_time",
)


@bp.route("/api/settings")
@login_required
@admin_required
def api_settings():
    settings = wd.get_settings()
    return jsonify({"ok": True,
                    "settings": {k: settings.get(k) for k in PUBLIC_SETTING_KEYS if k in settings}})


@bp.route("/api/settings", methods=["POST"])
@login_required
@admin_required
def api_settings_save():
    d = json_or_form()
    wd.save_settings({
        "default_reading_day": d.get("default_reading_day", "1"),
        "date_format": d.get("date_format", "%Y-%m-%d"),
        "max_usage_difference": d.get("max_usage_difference", "50"),
        "auto_backup_days": d.get("auto_backup_days", "7"),
    })
    wd.log_operation(current_username(), "设置", "修改系统设置")
    return jsonify({"ok": True})


# ============ 数据库选择 API（2026-10-15）============

@bp.route("/api/databases")
@login_required
@admin_required
def api_databases():
    """列出 data/ 目录下所有可用数据库（设置页「选择数据库」模块）。"""
    try:
        return jsonify({"ok": True, "current": wd.get_current_db_name(),
                        "current_name": wd.get_current_db_name(),
                        "current_path": wd.get_current_db_path(),
                        "data": wd.list_available_databases()})
    except Exception as e:
        wd.logger.exception("列出数据库失败")
        return jsonify({"ok": False, "msg": f"读取数据库列表失败：{e}"})


@bp.route("/api/database/browse", methods=["POST"])
@login_required
@admin_required
def api_database_browse():
    """列举目录内容，返回文件浏览器弹窗所需的数据（含每个文件的完整绝对路径）。

    2026-10-15：原先这里弹的是 tkinter 原生对话框，但本项目的解释器**没有编译
    tkinter**（`No module named 'tkinter'`，且该模块无法用 pip 安装）。
    故改为后端列举目录 + 前端弹窗展示，既不破坏环境，又能拿到真实绝对路径。
    """
    d = json_or_form()
    path = (d.get("path") or "").strip()      # 空 = 从默认数据目录开始
    try:
        ok, data = wd.list_dir_entries(path)
    except Exception as e:                     # 兜底：绝不打成 500
        wd.logger.exception("列举数据库目录失败")
        return jsonify({"ok": False, "msg": f"读取目录失败：{e}"})
    if not ok:
        return jsonify({"ok": False, "msg": data})
    return jsonify({"ok": True, **data})


@bp.route("/api/database/switch", methods=["POST"])
@login_required
@admin_required
def api_database_switch():
    """热切换数据源：成功后立即生效，无需重启应用。

    target 既可以是文件名（列表内选择），也可以是完整绝对路径（文件对话框选中）。
    """
    d = json_or_form()
    target = (d.get("path") or d.get("name") or "").strip()
    old = wd.get_current_db_path()
    ok, msg = wd.switch_database(target)
    if not ok:
        # 切换失败：数据源与连接保持原样，这里只回报明确原因
        wd.logger.warning("切换数据库被拒绝（当前仍为 %s）：%s", old, msg)
        return jsonify({"ok": False, "msg": msg, "current": wd.get_current_db_path()})
    # 日志写在新库里；切库本身已由数据层落 logger，这里再补一条便于在页面上核对
    wd.log_operation(current_username(), "设置", f"切换数据库: {old} → {wd.get_current_db_path()}")
    return jsonify({"ok": True, "msg": msg, "current": wd.get_current_db_path(),
                    "current_name": wd.get_current_db_name()})


@bp.route("/api/backup", methods=["POST"])
@login_required
@admin_required
def api_backup():
    try:
        dest = wd.backup_database()
        wd.log_operation(current_username(), "备份", f"备份数据库: {os.path.basename(dest)}")
        return jsonify({"ok": True, "msg": f"备份成功: {os.path.basename(dest)}"})
    except Exception as e:
        return jsonify({"ok": False, "msg": f"备份失败: {e}"})


@bp.route("/api/backups")
@login_required
@admin_required
def api_backups():
    return jsonify({"ok": True, "data": wd.list_backups()})


@bp.route("/api/restore", methods=["POST"])
@login_required
@admin_required
def api_restore():
    d = json_or_form()
    name = d.get("name", "")
    path = os.path.join(wd.BACKUP_DIR, os.path.basename(name))
    ok, msg = wd.restore_database(path)
    if ok:
        wd.log_operation(current_username(), "恢复", f"从备份恢复: {name}")
    return jsonify({"ok": ok, "msg": msg or "恢复成功"})


@bp.route("/api/backup/delete", methods=["POST"])
@login_required
@admin_required
def api_backup_delete():
    d = json_or_form()
    name = d.get("name", "")
    # 审计日志已下沉到 wd.delete_backup（数据层）—— 任何调用方都留痕，
    # 不只是走 API 的那条路径。此处不再重复写，避免一条操作出现两条日志。
    ok, msg = wd.delete_backup(name, username=current_username())
    return jsonify({"ok": ok, "msg": msg or "备份已删除"})


@bp.route("/api/reset-data", methods=["POST"])
@login_required
@admin_required
def api_reset_data():
    try:
        wd.reset_database()
    except Exception as e:
        return jsonify({"ok": False, "msg": f"清空业务数据失败: {e}"})
    wd.log_operation(current_username(), "初始化", "清空业务数据（已自动备份）")
    return jsonify({"ok": True, "msg": "数据已初始化（清空前已自动备份）"})


@bp.route("/api/logs")
@login_required
@admin_required
def api_logs():
    return jsonify({"ok": True, "data": wd.list_logs(300)})


@bp.route("/api/logs/clear", methods=["POST"])
@login_required
@admin_required
def api_logs_clear():
    """清空操作日志（不可逆）"""
    try:
        wd.clear_logs()
        return jsonify({"ok": True, "msg": "操作日志已清空"})
    except Exception as e:
        return jsonify({"ok": False, "msg": f"清空日志失败: {e}"})

