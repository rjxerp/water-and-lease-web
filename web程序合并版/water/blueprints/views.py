# -*- coding: utf-8 -*-
"""页面路由：登录/登出与各页面渲染（C1 蓝图拆分自 app.py，纯搬运未改逻辑）"""

from flask import Blueprint, request, session, render_template, redirect, url_for

from core import web_data as wd
from core.helpers import (login_required, admin_required, current_username, client_ip,
                          session_pwd_sig, SESSION_PWD_SIG_KEY)

bp = Blueprint("views", __name__)

# ============ 页面 ============

@bp.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        # S4（第二批重构）：登录失败限速改为「账号 / 账号+IP / IP」三维度滑动窗口，
        # 状态落库、重启不清零；单源攻击者打不到账号维度阈值，无法定向锁死 admin。
        ip = client_ip()
        locked, _retry, reason = wd.login_lock_status(username, ip)
        if locked:
            return render_template("login.html", error=reason)
        user, err = wd.verify_user(username, password)
        if err:
            wd.register_login_failure(username, ip)
            return render_template("login.html", error=err)
        # 登录成功：清零该账号维度的失败计数（IP 维度按窗口自然老化）
        wd.reset_login_failure(username, ip)
        session["user"] = {"id": user["id"], "username": user["username"], "role": user["role"]}
        # B-3：把「口令指纹」写进会话 —— 之后每次请求回查 users 表比对，
        # 用户改密码 / 被禁用 / 角色被改时，这个旧会话立即失效。
        session[SESSION_PWD_SIG_KEY] = session_pwd_sig(user["password"])
        # 2026-11-20：开启「永久会话」，PERMANENT_SESSION_LIFETIME（12 小时）才真正生效 ——
        # 此前全项目没有任何一处设置 session.permanent，Cookie 一直是浏览器会话级的，
        # 12 小时有效期形同虚设（浏览器一关就掉线，超时配置也从未生效）。
        # 设置后登录 Cookie 会带上 Expires/Max-Age，且每次请求自动续期。
        session.permanent = True
        # S4 + 第一批强化：仍在使用默认弱口令（admin/admin）时，会话里持续保留标记，
        # 仪表盘会一直显示警告条并可一键改密，直到改密成功才由 /api/profile/password 清除。
        if username == "admin" and password == "admin":
            session["weak_pwd"] = True
        else:
            session.pop("weak_pwd", None)
        wd.log_operation(username, "登录", "用户登录系统")
        return redirect(url_for("views.dashboard"))
    return render_template("login.html")


@bp.route("/logout")
def logout():
    wd.log_operation(current_username(), "登出", "用户退出系统")
    session.clear()
    # Task #21（2026-10-01）：url_for 的蓝图相对短名在 Flask 2.3 起已移除，
    # 这里必须写全名，否则点「退出登录」直接 500 且 session.clear() 执行不到、
    # 会话清不掉 —— 用户以为退出了，其实还登录着。
    return redirect(url_for("views.login_page"))


@bp.route("/")
@login_required
def dashboard():
    # 弱口令标记改为「持续显示」：不再 pop，改密成功后由 /api/profile/password 清除
    return render_template("dashboard.html", weak_pwd=session.get("weak_pwd", False))


@bp.route("/tenants")
@login_required
@admin_required
def tenants_page():
    return render_template("tenants.html")


@bp.route("/meters")
@login_required
@admin_required
def meters_page():
    return render_template("meters.html")


@bp.route("/prices")
@login_required
@admin_required
def prices_page():
    return render_template("prices.html")


@bp.route("/readings")
@login_required
def readings_page():
    return render_template("readings.html")


@bp.route("/charges")
@login_required
@admin_required
def charges_page():
    return render_template("charges.html")


@bp.route("/payments")
@login_required
@admin_required
def payments_page():
    return render_template("payments.html")


@bp.route("/arrears")
@login_required
@admin_required
def arrears_page():
    return render_template("arrears.html")


@bp.route("/settlements")
@login_required
@admin_required
def settlements_page():
    return render_template("settlements.html")


@bp.route("/reports")
@login_required
def reports_page():
    return render_template("reports.html")


@bp.route("/users")
@login_required
@admin_required
def users_page():
    return render_template("users.html")


@bp.route("/settings")
@login_required
@admin_required
def settings_page():
    return render_template("settings.html")


@bp.route("/help")
@login_required
def help_page():
    return render_template("help.html", db_path=wd.DB_PATH)


@bp.route("/api/about")
@login_required
def api_about():
    """「帮助 / 关于」模块动态加载的系统信息。"""
    return wd.get_system_overview()

