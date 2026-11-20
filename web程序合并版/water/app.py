#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
水电费管理系统 Web 版 - Flask 主程序（C1 蓝图拆分后）
启动: python app.py  (默认 http://127.0.0.1:8088)
业务路由在 blueprints/ 目录，共享工具在 helpers.py
"""
import os
import sys
from datetime import datetime, timedelta

from flask import Flask, session, request, jsonify
from flask.sessions import SecureCookieSessionInterface

from core import web_data as wd
from version import APP_VERSION

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
app.secret_key = wd.get_or_create_secret_key()
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024


def _env_on(name):
    """把环境变量当布尔开关读（1 / true / yes / on 为真）。"""
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


# ============ 运行期开关（第三批 · Task #22 生产化入口）============
#   WATER_SERVER=waitress  由 `run.py --prod` 设置 → 改用多线程 WSGI 服务器；
#                          未安装 waitress 包时自动回退 Flask 自带服务器，绝不因此启动失败。
#   WATER_THREADS=N        waitress 工作线程数（默认 8）。
#   TRUST_PROXY=1          前面有**可信**反向代理（TLS 终止在代理上）。与 core/helpers.py
#                          的 client_ip() 采信 X-Forwarded-For 是同一个开关、同一套语义。
#   HSTS_MAX_AGE=N         只在**确实走 HTTPS**时设置（秒）。明文 HTTP 上发 HSTS 会把站点
#                          锁死（浏览器强制升级 https，且过期前无法回退），因此默认 0 = 不发。
SERVER_MODE = (os.environ.get("WATER_SERVER", "") or "").strip().lower()
TRUST_PROXY = _env_on("TRUST_PROXY")
try:
    WATER_THREADS = max(1, int(os.environ.get("WATER_THREADS", "8") or 8))
except ValueError:
    WATER_THREADS = 8
try:
    HSTS_MAX_AGE = max(0, int(os.environ.get("HSTS_MAX_AGE", "0") or 0))
except ValueError:
    HSTS_MAX_AGE = 0
# CSP 模式（2026-11-20 新增）：report（只报告，默认）| enforce（强制）| off（关闭）
#   默认 report 的原因：当前模板仍有 15 处内联 <script> + 119 处 on* 事件属性，
#   直接 enforce 会让页面当场失效。先用 Report-Only 摸清改造点，再切 enforce。
CSP_MODE = (os.environ.get("CSP_MODE", "") or "report").strip().lower()
if CSP_MODE not in ("report", "enforce", "off"):
    CSP_MODE = "report"

# CSP 策略（Report-Only 与 enforce 共用同一条）。
#   script-src 'self'            —— 只允许同源脚本；**不含 'unsafe-inline'**，
#                                   这样 Report-Only 才能精确报告出哪些内联脚本需要改造
#   style-src 'self' 'unsafe-inline' —— 模板有 104 处 style 属性，暂必须放开行内样式
#   img-src 'self' data:         —— logo 与内嵌图片
#   object-src 'none'            —— 禁止 <object>/<embed>（含 Flash 类插件）
#   base-uri 'self'              —— 禁止 <base> 改写相对路径基准
#   frame-ancestors 'self'       —— 与 X-Frame-Options: SAMEORIGIN 口径一致
_CSP_DIRECTIVES = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'self'"
)


def _build_csp_header():
    """构造 CSP 头值；CSP_MODE=off 时返回空串（不下发）。"""
    if CSP_MODE == "off":
        return ""
    return _CSP_DIRECTIVES

# 安全加固（第一批）：显式收紧会话 Cookie 属性
#   HttpOnly        —— JS 读不到会话 Cookie，降低 XSS 窃取会话的风险（Flask 默认已是 True，显式写出）
#   SameSite=Lax    —— 跨站发起的表单提交/子请求默认不带 Cookie，从 Cookie 层挡住绝大多数 CSRF
#   SECURE          —— 默认 False：本系统以 http://127.0.0.1 明文访问，置 True 会导致 Cookie
#                      直接下发失败。等上了 HTTPS，用环境变量 SESSION_COOKIE_SECURE=1 打开即可；
#                      已经开了 HSTS 就说明这是 HTTPS 部署，此时自动打开（不必重复配置）。
_cookie_secure_env = os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower()
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (_cookie_secure_env in ("1", "true", "yes", "on")
                                       if _cookie_secure_env else HSTS_MAX_AGE > 0)
# 会话有效期：12 小时。
# 2026-11-20 修复：此前**全项目没有任何一处设置 session.permanent = True**，
# 而 Flask 只有在 session.permanent 为真时才用 PERMANENT_SESSION_LIFETIME 计算过期时间，
# 也才会给 Cookie 加上 Expires/Max-Age —— 也就是说这个 12 小时配置此前完全没生效
# （Cookie 是浏览器会话级的，浏览器一关就没了）。
# 现在登录时（blueprints/views.py）显式设置 session.permanent = True，
# 登录响应带 Expires/Max-Age，之后每请求自动续期（Flask 默认 SESSION_REFRESH_EACH_REQUEST=True）。
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)


class _MaxAgeSessionInterface(SecureCookieSessionInterface):
    """在 Flask 原生会话 Cookie 上补一个 Max-Age 属性。

    为什么需要：Flask 的 save_session 只写 Expires（绝对时间点），
    而不写 Max-Age（相对存活秒数）。部分浏览器与代理对二者的取舍不一致
    —— 只认 Max-Age 的会忽略 Expires，只认 Expires 的在系统时钟被调整后会
    出现"Cookie 已过期但服务端认为仍有效"的错位。两个都写，两边都认。

    Expires 仍由 Flask 按 PERMANENT_SESSION_LIFETIME 计算并保留，
    Max-Age 与它取同一个时长，二者始终一致。
    """

    def save_session(self, app, session, response):
        super().save_session(app, session, response)
        # 逐个 Set-Cookie 头处理：只动本应用的会话 Cookie
        name = self.get_cookie_name(app)
        max_age = int(app.permanent_session_lifetime.total_seconds())
        cookies = response.headers.getlist("Set-Cookie")
        changed = False
        for i, raw in enumerate(cookies):
            if raw.startswith(name + "=") and "Max-Age=" not in raw:
                cookies[i] = raw + "; Max-Age=%d" % max_age
                changed = True
                break
        if not changed:
            return
        # 重建 Set-Cookie 头（保留其余响应头不变）
        del response.headers["Set-Cookie"]
        for raw in cookies:
            response.headers.add("Set-Cookie", raw)


app.session_interface = _MaxAgeSessionInterface()

# 反向代理（TLS 终止在代理上）时必须修正 scheme/host，否则上面的同源校验会拿
# Origin: https://公网域名 去比 request.host_url = http://127.0.0.1:8088 →
# **所有写请求一律 403**，而日志里只会看到"请求来源校验失败"，非常难查。
# 仅在运维显式声明 TRUST_PROXY=1（= 我确认前面那台代理可信）时启用。
if TRUST_PROXY:
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

PORT = int(os.environ.get("PORT", "8088"))
# 安全加固 S3：默认仅绑本机 127.0.0.1；如需局域网共享，设置环境变量 HOST=0.0.0.0 或 具体网卡 IP
HOST = os.environ.get("HOST", "127.0.0.1")


def setup_file_logging():
    """把 stdout/stderr 同时写入 logs/server.log。

    背景：start_web.bat 改用 pythonw.exe（无控制台窗口）后台常驻启动，
    避免最小化的黑窗被误关导致服务意外退出（这正是『打开页面空白』的直接原因之一）。
    pythonw 下 sys.stdout 可能为 None，这里逐流容错，保证日志文件始终可写。

    2026-11-17 新增：server.log 是**单文件追加写**，没有任何轮转机制，
    长期运行会无限增长（实测已 267 KB 且仍在涨）。启动时做一次按大小归档：
    超过上限（默认 5 MB）就改名为 server.log.1 并重新开一个空文件。
    """
    log_dir = os.path.join(BASE_DIR, "logs")
    log_path = os.path.join(log_dir, "server.log")
    try:
        os.makedirs(log_dir, exist_ok=True)
        # 按大小归档（失败不影响启动：归档只是防磁盘膨胀，不是功能必需）
        try:
            import sys as _sys
            _root = os.path.dirname(BASE_DIR)
            if _root not in _sys.path:
                _sys.path.insert(0, _root)
            from common.log_retention import rotate_log_file_by_size
            rotate_log_file_by_size(log_path, verbose=True)
        except Exception as e:
            print(f"[日志] server.log 归档跳过（{e}）")
        f = open(log_path, "a", encoding="utf-8", buffering=1)
    except Exception:
        return

    class _Tee:
        def __init__(self, *streams):
            self._streams = streams

        def write(self, s):
            for st in self._streams:
                if st is None:
                    continue
                try:
                    st.write(s)
                    st.flush()
                except Exception:
                    # 有意静默：这里就在往 stdout/stderr 写日志，一旦失败再"记日志"只会
                    # 重新走进同一个失败分支（递归），而且此刻出问题的正是日志这条链路本身。
                    pass

        def flush(self):
            for st in self._streams:
                if st is None:
                    continue
                try:
                    st.flush()
                except Exception:
                    # 同上：flush 失败即日志链路故障，此处必须静默。
                    pass

    try:
        sys.stdout = _Tee(sys.stdout, f)
        sys.stderr = _Tee(sys.stderr, f)
        f.write("\n" + "=" * 60 + f"\n启动于 {datetime.now():%Y-%m-%d %H:%M:%S}\n")
    except Exception as e:
        # 此时日志系统还没建立，只能尽力往**原始** stderr 写一行（绕开 _Tee），
        # 免得"没有日志文件"这件事本身也无声无息。
        try:
            sys.__stderr__.write(f"[日志] 无法重定向输出到 logs/server.log：{e}\n")
        except Exception:
            # 有意静默：这是日志链路的"最后一跳"。连原始 stderr 都写不进去时，
            # 已经不存在任何可用的报错通道了，再套一层 try 也没有意义。
            pass

# 注册蓝图（业务路由全部在各蓝图模块内）
from blueprints import (views, tenants, meters, prices, readings, charges,
                        payments, arrears, settlements, reports, admin)
for _bp in (views.bp, tenants.bp, meters.bp, prices.bp, readings.bp,
            charges.bp, payments.bp, arrears.bp, settlements.bp, reports.bp, admin.bp):
    app.register_blueprint(_bp)


# P1：请求级数据库连接复用——请求结束统一关闭 web_data 绑定在 flask.g 上的连接
@app.teardown_appcontext
def _close_request_db(exc=None):
    from flask import g
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except Exception as e:
            # 关闭失败不影响本次响应，但要留痕：持续出现通常意味着连接在泄漏。
            app.logger.warning("关闭请求级数据库连接失败: %s", e)


# ============ 安全加固（第一批）：CSRF 同源校验 + 安全响应头 ============

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def _origin_of(url):
    """取 URL 的 scheme://host[:port]（小写）；解析失败返回空串。"""
    try:
        from urllib.parse import urlsplit
        p = urlsplit(url or "")
        if not p.scheme or not p.netloc:
            return ""
        return "%s://%s" % (p.scheme.lower(), p.netloc.lower())
    except Exception:
        return ""


@app.before_request
def _csrf_origin_guard():
    """写请求同源校验：拦截浏览器发起的跨站表单提交（CSRF 纵深防御）。

    判定顺序：
      1. Origin 存在且非 "null" → 必须与本站同源，否则 403
      2. Origin 缺失则看 Referer，同样比对
      3. 两者都没有（curl / 脚本 / 自动化测试等非浏览器客户端）→ 放行

    SameSite=Lax 已在 Cookie 层挡掉绝大多数跨站写请求，这里再补一道显式校验：
    即使 Cookie 被带上，来源不对也一律拒绝执行。
    """
    if request.method in _SAFE_METHODS:
        return None
    origin = request.headers.get("Origin")
    referer = request.headers.get("Referer")
    candidate = origin if (origin and origin != "null") else referer
    if not candidate or candidate == "null":
        return None
    if _origin_of(candidate) == _origin_of(request.host_url):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "msg": "请求来源校验失败，已拒绝执行"}), 403
    return "请求来源校验失败，已拒绝执行（请从系统页面内操作）", 403


@app.after_request
def _security_headers(resp):
    """安全响应头（与 lease 子系统保持一致口径）"""
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    # 内部管理系统：禁止被搜索引擎收录
    resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    # HSTS（Task #22）：只有运维确认整站可走 HTTPS（HSTS_MAX_AGE > 0）时才下发。
    # 明文站点发这个头会把浏览器永久锁到 https —— 典型的"帮用户把站点搞挂"。
    if HSTS_MAX_AGE > 0:
        resp.headers.setdefault("Strict-Transport-Security", f"max-age={HSTS_MAX_AGE}")
    # ---- Permissions-Policy（2026-11-20 新增）----
    # 本系统是内部管理台，用不到地理位置/摄像头/麦克风等高权限 API，
    # 一律显式禁用 —— 零风险、零副作用，万一将来被嵌进 iframe 也能少一条攻击面。
    resp.headers.setdefault(
        "Permissions-Policy",
        "geolocation=(), camera=(), microphone=(), payment=(), usb=(), midi=()",
    )
    # ---- CSP（2026-11-20 新增，默认只报告不阻断）----
    # 现状：water 模板含 15 处内联 <script>、119 处 on* 事件属性、104 处 style 属性，
    #   直接上 enforce 会让页面当场失效。因此先用 **Report-Only** 模式：
    #   浏览器把违规写进控制台/上报端，**不拦截**页面 —— 用于摸清需要改造的点，
    #   待内联脚本改为外链或加 nonce 后，再把 CSP_MODE 切到 enforce 转为强制。
    # 运维可设环境变量 CSP_MODE=report|enforce|off 控制（默认 report）。
    _csp = _build_csp_header()
    if _csp:
        if CSP_MODE == "enforce":
            resp.headers.setdefault("Content-Security-Policy", _csp)
        else:
            resp.headers.setdefault("Content-Security-Policy-Report-Only", _csp)
    return resp


def _maintenance_response():
    msg = "系统正在维护中（数据库恢复），写操作已暂停，请稍后重试"
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "msg": msg}), 503
    return msg, 503


@app.before_request
def _maintenance_guard():
    """维护模式（数据库恢复）期间：**所有**写请求直接 503。

    为什么必须在 HTTP 层再拦一道：web_data 里相当一部分写函数是
    `get_db() + conn.execute(...) + conn.commit()` 直接落库的（create_tenant /
    create_meter / update_* ...），并不经过 execute()。只守数据访问层入口会漏掉
    一大半写路径，恢复期间照样能被写进去。
    """
    if request.method in _SAFE_METHODS:
        return None
    if not wd.in_maintenance():
        return None
    app.logger.warning("维护模式拦截写请求 %s %s", request.method, request.path)
    return _maintenance_response()


@app.errorhandler(wd.MaintenanceInProgress)
def _handle_maintenance(e):
    """异常兜底：任何漏过 before_request 的维护期写入，统一 503 + 中文提示。

    没有这个处理器的话，写请求会以一个通用 500 收场，前端只能看到
    「服务器错误」，完全不知道是「正在恢复、稍后重试」。
    """
    app.logger.warning("维护模式拦截写请求 %s %s: %s", request.method, request.path, e)
    return _maintenance_response()


@app.context_processor
def inject_user():
    user = session.get("user")
    return {"current_user": user or {}, "now": datetime.now(),
            "db_path": wd.DB_PATH, "version": APP_VERSION}


# ============ 自动备份 ============

def auto_backup_if_due():
    """按设置间隔自动备份（启动时调用）"""
    try:
        settings = wd.get_settings()
        days = int(settings.get("auto_backup_days", 0) or 0)
        if days <= 0:
            return
        last = settings.get("last_backup_time", "")
        if last:
            last_dt = datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
            if (datetime.now() - last_dt).days < days:
                return
        wd.backup_database()
        print(f"[备份] 自动备份完成（间隔 {days} 天）")
    except Exception as e:
        print(f"[备份] 自动备份失败: {e}")


def bootstrap():
    """启动自检：初始化数据库 + 到期自动备份。

    P0 修复（白屏根因）：整段流程不允许抛出异常。
    旧版本直接调用 wd.init_database()，一旦数据库被占用/只读/权限不足就抛错，
    进程随即退出、8088 无人监听，用户打开浏览器只能看到一片空白页。
    这里保证「最差也能把服务监听起来」，让用户看到登录页或明确报错。
    """
    try:
        wd.init_database()
    except Exception as e:
        print(f"[启动] 数据库初始化失败（继续启动，页面可能提示错误）: {e}")
    try:
        auto_backup_if_due()
    except Exception as e:
        print(f"[启动] 自动备份失败（不影响使用）: {e}")


def check_db_writable():
    """启动时探测数据库是否可写，不可写则打印明确提示（避免用户面对白屏不知所措）。"""
    try:
        import sqlite3
        conn = sqlite3.connect(wd.DB_PATH, timeout=3)
        try:
            conn.execute("BEGIN IMMEDIATE")   # 申请写锁，只读库/被占用会失败
            conn.rollback()
        finally:
            conn.close()
    except Exception as e:
        print("-" * 50)
        print("⚠️  数据库当前不可写，部分功能会失败：")
        print(f"    {wd.DB_PATH}")
        print(f"    原因: {e}")
        print("    处理: 确认没有其它程序/同步盘占用该文件，且所在目录有写权限；")
        print("          或先用本机『stop_web.bat』结束残留进程后再启动。")
        print("-" * 50)


def serve_application():
    """启动 HTTP 服务：生产模式优先用 waitress，否则回退 Flask 自带服务器。

    为什么要生产模式：Flask 的 `app.run()` 是**开发服务器**，官方明确写了不能用于生产
    （单线程处理、缺少请求队列保护、异常信息更外露）。waitress 是纯 Python 的 WSGI 服务器，
    Windows 上不需要编译任何东西，`run.py --prod` 一键切换，默认行为保持不变。
    返回实际使用的服务器名（供启动横幅/自检输出）。
    """
    if SERVER_MODE in ("waitress", "prod", "production"):
        try:
            from waitress import serve
        except ImportError:
            print("[启动] 未安装 waitress，回退 Flask 自带服务器（功能不受影响）。")
            print("       需要生产模式请执行: pip install waitress")
        else:
            print(f"  服务器: waitress（{WATER_THREADS} 线程）")
            # clear_untrusted_proxy_headers 默认开启会把 X-Forwarded-* 一律抹掉，
            # 那样 TRUST_PROXY=1 时 client_ip() 就永远拿不到真实客户端 IP（登录限速的
            # IP 维度会退化成"全是代理自己的 IP"，限速形同虚设）。因此只在运维声明了
            # 可信代理时放行这些头 —— 与上面的 ProxyFix 是同一个开关。
            serve(app, host=HOST, port=PORT, threads=WATER_THREADS,
                  ident="WaterElectricity",
                  clear_untrusted_proxy_headers=not TRUST_PROXY)
            return "waitress"
    print("  服务器: Flask 内置（单机/开发；生产环境请加 --prod）")
    app.run(host=HOST, port=PORT, debug=False)
    return "flask"


if __name__ == "__main__":
    setup_file_logging()
    bootstrap()
    print("=" * 50)
    print("水电费管理系统 Web 版")
    print(f"  地址: http://127.0.0.1:{PORT}")
    print(f"  数据库: {wd.DB_PATH}")
    if HSTS_MAX_AGE > 0:
        print(f"  安全: HSTS 已开启（max-age={HSTS_MAX_AGE}），"
              f"会话 Cookie Secure={'开' if app.config['SESSION_COOKIE_SECURE'] else '关'}")
    print("=" * 50)
    check_db_writable()
    try:
        serve_application()
    except Exception as e:
        # 端口被占用等致命错误：写进日志文件，而不是让进程无声无息地消失
        print(f"[致命] 服务启动失败: {e}")
        print("       处理: 先运行『stop_web.bat』释放 8088 端口，再重新启动。")
        raise
