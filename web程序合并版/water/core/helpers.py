# -*- coding: utf-8 -*-
"""共享工具（C1 蓝图拆分自 app.py，纯搬运未改逻辑）：认证装饰器与通用辅助函数。"""
import io
import os
import re
import hmac
import logging
import functools

from flask import session, redirect, url_for, jsonify, request, render_template, g

logger = logging.getLogger("helpers")

# B3：单次导入最大行数（防止超大文件一次性读入内存撑爆进程）
MAX_IMPORT_ROWS = 50000
# 2026-10-01：本文件底部新增 collect_limited/open_xlsx_readonly 等流式辅助，
# 让导入在「读到第 N+1 行」时就中止，而不是整表入内存后再判断行数。

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 项目根（core 包的上一级，整合调整）

def _money(x):
    """金额四舍五入到分（2 位小数），消除二进制浮点累加误差（如 6262.499999999999）"""
    return round(float(x), 2)


import re as _re

# Windows/文件系统非法字符：/ \ : * ? " < > | 以及控制字符；用于净化下载文件名（安全 B1）
_ILLEGAL_FILENAME_CHARS = _re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_filename_part(s):
    """将字符串净化为安全的文件名片段：剔除非法字符，过长截断，空则回退为 '未知'"""
    if s is None:
        s = ""
    s = _ILLEGAL_FILENAME_CHARS.sub("_", str(s)).strip().strip("._")
    if len(s) > 40:
        s = s[:40]
    return s or "未知"


def _sanitize_workbook(wb):
    """导出 Excel 公式注入防护（安全 S6）：任何以 = + - @ \\t 开头的字符串单元格，
    前缀单引号使其成为 Excel 文本而非公式，避免恶意公式在打开文件时被执行。
    租户名/电话/备注/收费人等用户可控字段均受此保护。"""
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value[:1] in "=+-@\t":
                    cell.value = "'" + cell.value


# reportlab 中文字体：优先项目自带 TTF，其次系统字体，Linux 沙箱回退到内置 CID 字体（免字体文件）
_CJK_FONT_NAME = None


def get_cjk_font():
    """返回可用于中文渲染的 reportlab 字体名；失败返回 None。结果缓存。"""
    global _CJK_FONT_NAME
    if _CJK_FONT_NAME is not None:
        return _CJK_FONT_NAME or None
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except Exception:
        _CJK_FONT_NAME = False
        return None
    # 1) 项目内自带字体（与本地行为一致）
    for cand in (os.path.join(BASE_DIR, "simhei.ttf"),
                 os.path.join(BASE_DIR, "fonts", "simhei.ttf")):
        if os.path.exists(cand):
            try:
                pdfmetrics.registerFont(TTFont("CJK", cand))
                _CJK_FONT_NAME = "CJK"
                return "CJK"
            except Exception as e:
                # 单个候选字体注册失败就换下一个，属正常回退；记 debug，便于定位
                # 「PDF 导出中文变成方块」这类只能靠线索猜的问题。
                logger.debug("注册中文字体失败 %s: %s", cand, e)
    # 2) Windows 系统字体
    for cand in (r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc"):
        if os.path.exists(cand):
            try:
                if cand.endswith(".ttc"):
                    pdfmetrics.registerFont(TTFont("CJK", cand, subfontIndex=0))
                else:
                    pdfmetrics.registerFont(TTFont("CJK", cand))
                _CJK_FONT_NAME = "CJK"
                return "CJK"
            except Exception as e:
                logger.debug("注册系统字体失败 %s: %s", cand, e)
    # 3) reportlab 内置 CID 中文字体（Linux 沙箱免字体文件）
    try:
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        _CJK_FONT_NAME = "STSong-Light"
    except Exception:
        _CJK_FONT_NAME = False
    return _CJK_FONT_NAME or None




def client_ip():
    """取客户端 IP，用于登录限速的 IP 维度。

    默认只信 request.remote_addr —— X-Forwarded-For 是客户端可任意伪造的请求头，
    无条件采信等于把限速交给攻击者自己决定。只有当前面确实部署了可信反向代理时，
    才通过环境变量 TRUST_PROXY=1 打开 XFF 解析（取最左侧地址）。
    """
    try:
        from flask import request
        if os.environ.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on"):
            xff = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if xff:
                return xff
        return request.remote_addr or ""
    except Exception:
        return ""


def json_or_form():
    """取请求体（JSON 优先，其次表单），**恒定返回可变 dict**。

    背景（2026-10-01 第二批）：原写法 `request.get_json(silent=True) or request.form`
    在没有 JSON 体时返回 Werkzeug 的 ImmutableMultiDict，视图里任何 `d["x"] = ...`
    都会抛 TypeError → 500 —— 一个空 body 的探测请求就能把接口打崩。
    这里统一 `dict(...)` 包一层，调用方拿到的永远是可变 dict。
    没有任何请求体时返回空 dict，交由各接口自己的参数校验去报「缺参数」。
    """
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return dict(data)
    return dict(request.form)


def login_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = session.get("user")
        if not user:
            return redirect(url_for("views.login_page"))
        # B-3：会话有效性复核 —— 禁用/删号/降权/改密后旧会话立即失效
        ok, reason = session_user_valid()
        if not ok:
            return _reject_stale_session(reason)
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    """要求管理员角色（2026-10-01 第二批 · 角色-路由权限矩阵）。

    统一挂在「主数据 + 所有非抄表写操作 + 系统管理」上；只读列表/导出仍是 @login_required
    （抄表页需要租户与水电表数据）。

    返回形态按调用方区分：
      - /api/ 前缀：JSON 403，前端 fetch 直接可读（原有行为，保持不变）；
      - 页面路由：渲染 403.html，避免用户在浏览器里直接看到一段 JSON。
    """
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = session.get("user") or {}
        if user:
            # B-3：管理员身份同样要复核（被禁用/降权后不能继续用旧会话当管理员）
            ok, reason = session_user_valid()
            if not ok:
                return _reject_stale_session(reason)
        if user.get("role") != "管理员":
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "msg": "需要管理员权限"}), 403
            return render_template("403.html",
                                   reason="该页面仅管理员可访问",
                                   role=user.get("role") or "—"), 403
        return f(*args, **kwargs)
    return wrapper


def current_username():
    """获取当前登录用户名；非 Flask 请求上下文（单元测试/脚本）时返回空串避免崩溃。"""
    try:
        return (session.get("user") or {}).get("username", "")
    except Exception:
        return ""


# ============ 会话有效性校验（B-3）============
# 会话里的 user 是**登录那一刻**的快照。管理员禁用账号、降级角色，
# 或用户改了密码之后，旧会话必须立刻失效 —— 否则被禁用的账号仍能拿旧 Cookie 进门。
#
# 做法（与 lease 侧 auth.get_current_user 同一思路，换成 Flask 会话的口令指纹）：
#   ① 登录时把「口令指纹」写进会话；
#   ② 每次请求按 users.id **主键**回查一次（走索引，非全表扫描），
#      比对：账号是否还在、是否启用、角色是否被改、口令指纹是否变了。
# 校验结果按请求缓存（flask.g），一次请求最多查一次库。

SESSION_PWD_SIG_KEY = "pwd_sig"


def session_pwd_sig(password_hash):
    """口令指纹：库中口令哈希的短摘要（单向，推不出原口令）。

    改密码 → 库里的哈希变了 → 指纹变了 → 旧会话当场失效。
    """
    return _wd.password_signature(password_hash)


def _validate_session_user(user):
    """核对会话里的用户与库中最新状态是否仍然一致。

    返回 (是否有效, 原因)。
    会话里没有 id 的（老会话 / 外部构造）不做回查，保持既有行为。
    """
    uid = user.get("id")
    if not uid:
        return True, ""
    try:
        row = _wd.get_user_by_id(uid)
    except Exception as e:
        # 库暂时读不出来：放行。不能因为一次读失败把所有人踢下线。
        logger.warning("会话校验回查用户失败（本次放行）: %s", e)
        return True, ""
    if not row:
        return False, "账号不存在或已被删除，请重新登录"
    if (row.get("status") or "") != "启用":
        return False, "账号已被禁用，请重新登录"
    if (row.get("role") or "") != (user.get("role") or ""):
        # 角色被改（升/降级）→ **同步会话里的角色为库中最新角色**，而不是作废会话。
        #
        # 为什么这样改（2026-11-20）：原实现是「角色一变就要求重新登录」。
        # 那对**降级**场景过于粗暴 —— 管理员把某人从管理员降为抄表员后，
        # 该用户的会话直接 401 被踢出，业务被迫中断。
        # 而正确做法是：**权限立即按新角色收缩**（降级后立刻失去管理员接口），
        # 同时不打断其正在进行的普通业务操作。
        #
        # 与 lease 侧口径一致：lease 的 `get_current_user` 返回的是**库中当前 role**
        # （不是 token 里存的那个），即角色变更自动生效、用户无需重登。
        # 两套子系统此前行为不一致，现已拉齐。
        #
        # 升权场景同样自动生效 —— 管理员的升职操作是其明确意图。
        try:
            user["role"] = row.get("role") or ""
            # Flask 的 session 是签名 cookie：只改嵌套 dict 不会触发重新签名，
            # 必须**重新赋值顶层 key** 并置 session.modified，否则改动不会被保存。
            session["user"] = user
            session.modified = True
            logger.info("会话角色已同步为最新角色: user=%s role=%s", user.get("username"), user["role"])
        except Exception as e:
            logger.warning("同步会话角色失败（按权限变更处理，要求重新登录）: %s", e)
            return False, "账号权限已变更，请重新登录"
    sig = session.get(SESSION_PWD_SIG_KEY)
    if sig:
        expect = _wd.password_signature(row.get("password"))
        if not hmac.compare_digest(str(sig), str(expect)):
            return False, "密码已变更，请重新登录"
    return True, ""


def session_user_valid():
    """校验当前会话是否仍然有效（结果按请求缓存）。返回 (是否有效, 原因)。"""
    user = session.get("user")
    if not user:
        return False, "未登录"
    try:
        cached = getattr(g, "_wd_session_user_state", None)
    except RuntimeError:
        cached = None
    if cached is None:
        cached = _validate_session_user(user)
        try:
            g._wd_session_user_state = cached
        except RuntimeError:
            pass
    return cached


def _reject_stale_session(reason):
    """会话已失效：清掉本地会话并按接口类型返回 401 / 302 登录页。"""
    session.clear()
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "msg": reason}), 401
    return redirect(url_for("views.login_page"))


def parse_int(v, default=None):
    """将请求参数安全转为 int；为空返回 default，非法返回 None（避免 ValueError → 500，E1）。"""
    if v is None or v == "":
        return default
    try:
        return int(v)
    except (ValueError, TypeError):
        return None


# ============ 月份参数校验（2026-10-01 安全加固 · 第一批） ============
# 背景：此前 month 参数完全不校验，`month=2026-13` / `month=abc` 会静默穿透到 SQL，
# 返回 0 条让人误以为「本月无数据」，而实际只是参数写错了。

_MONTH_RE = _re.compile(r"^(\d{4})-(\d{1,2})$")


def normalize_month(value, allow_empty=True):
    """把用户传入的月份参数归一化为 'YYYY-MM'。

    返回 (month, error_msg)，两者互斥：
      - 空值：allow_empty=True → ("", None)；allow_empty=False → (None, "请选择费用月份")
      - 合法：'2026-09' / '2026-9' → ("2026-09", None)（月份补零）
      - 非法：'2026-13' / 'abc' / '2026/09' → (None, "中文提示")
    """
    s = ("" if value is None else str(value)).strip()
    if not s:
        if allow_empty:
            return "", None
        return None, "请选择费用月份"
    m = _MONTH_RE.match(s)
    if not m:
        return None, "月份格式不正确，应为 YYYY-MM（如 2026-09）"
    year, mon = int(m.group(1)), int(m.group(2))
    if not (2000 <= year <= 2100) or not (1 <= mon <= 12):
        return None, "月份超出有效范围（年份 2000-2100，月份 01-12）"
    return "%04d-%02d" % (year, mon), None


def bad_request(msg, extra=None):
    """统一的 400 响应：JSON 体 + 中文提示（前端 api() 可直接读 msg）。"""
    payload = {"ok": False, "msg": msg}
    if extra:
        payload.update(extra)
    return jsonify(payload), 400


# ============ 导入失败文案友好化（2026-10-01 · 第一批） ============
# 背景：此前直接把第三方库的英文异常回显给用户（如 'File is not a zip file'），
# 用户看不懂，同时也向外泄露了库内部实现细节。

_IMPORT_ERROR_RULES = (
    ("not a zip file", "文件不是有效的 .xlsx 格式，请用 Excel 打开后「另存为 .xlsx」再重试"),
    ("file is not a zip", "文件不是有效的 .xlsx 格式，请用 Excel 打开后「另存为 .xlsx」再重试"),
    ("does not support", "文件格式不受支持，请在 Excel 中「另存为 .xlsx」后重试"),
    ("unsupported format", "文件不是有效的 .xls 格式，请在 Excel 中「另存为 .xlsx」后重试"),
    ("corrupt", "文件已损坏或格式不受支持，请在 Excel 中「另存为 .xlsx」后重试"),
    ("permission denied", "文件正被其它程序（如 Excel）占用，请关闭后重试"),
    ("no such file", "上传的文件未能保存，请重新选择文件"),
    ("contains no", "工作簿里没有可用的工作表"),
)


def friendly_import_error(e, default="导入失败，请检查文件内容后重试"):
    """把第三方库抛出的英文异常转成用户可读的中文提示，且不回显原始异常文本。"""
    low = (str(e) or "").lower()
    for key, msg in _IMPORT_ERROR_RULES:
        if key in low:
            return msg
    if isinstance(e, (KeyError, IndexError, TypeError)):
        return "文件内容不完整或列结构与模板不一致，请对照模板检查后重试"
    return default


def import_response(payload):
    """导入结果 → HTTP 响应：成功 200，失败统一 400 + 中文文案。

    失败的 payload 里可能还带着 failed_reasons 等明细，这里原样透出，只补 msg 与状态码。
    """
    if isinstance(payload, dict) and payload.get("ok"):
        return jsonify(payload)
    body = dict(payload or {})
    body["ok"] = False
    body.setdefault("msg", "导入失败，请检查文件内容后重试")
    return jsonify(body), 400


def parse_pagination(page_arg, size_arg, default_size=20, max_size=200):
    """解析分页参数，返回 (page, size)（P4）。

    page 与 size 均未传时返回 (None, None)，表示「不分页，返回全量」——
    供下拉选项、报表等内部消费方继续拿到完整数据，保持向后兼容。
    列表页会同时传 page/size，此时夹取：page 最小 1，size 限制在 [1, max_size]。
    """
    if page_arg is None and size_arg is None:
        return None, None
    page = parse_int(page_arg, 1)
    size = parse_int(size_arg, default_size)
    if not page or page < 1:
        page = 1
    if not size or size < 1:
        size = default_size
    if size > max_size:
        size = max_size
    return page, size


def pagination_meta(page, size, total):
    """根据 parse_pagination 的结果与总条数，返回分页元信息 dict（page/size/pages）。

    size 为 None（未请求分页）时返回全量语义：page=1, size=total, pages=1 或 0，
    供下拉/报表等内部消费方继续沿用旧版「data 即全量」的读取方式。
    """
    if size is None:
        return {"page": 1, "size": total, "pages": 1 if total else 0}
    pages = (total + size - 1) // size if size else 0
    return {"page": page, "size": size, "pages": pages}



# ============ Excel 导入流式读取（2026-10-01 第二批 · P2）============
# 背景：三个导入接口此前都是「load_workbook 整表入内存 → 再判断 len(all_rows)」，
# 16MB 请求上限内的超大 xlsx 依然能把进程撑爆。下面的辅助函数让读取变成
# 「边读边计数、超限即中止」，内存占用与文件行数脱钩。

class ImportTooLarge(Exception):
    """导入行数超过上限：用于在流式读取过程中立即中止，不再继续消费后续行。"""

    def __init__(self, limit):
        super().__init__(f"导入行数超过上限 {limit}")
        self.limit = limit


def import_too_large_response(limit=MAX_IMPORT_ROWS):
    """行数超限时的统一返回体（沿用原有中文文案口径）。"""
    return {"ok": False,
            "msg": f"导入行数过多（超过 {limit} 行），单次最多 {limit} 行，请拆分文件分批导入"}


def collect_limited(row_iter, limit=MAX_IMPORT_ROWS, width=None):
    """流式收集非空数据行。

    - 逐行消费 row_iter，整行为空的行跳过（与原 all_rows 过滤规则一致）；
    - 行数一旦超过 limit 立刻抛 ImportTooLarge，**不再读取后续行**——
      这是把「整表先入内存再判行数」改成「边读边计数、超限即中止」的关键；
    - width 给定时，短行右侧补 None，保证按列名取下标不会 IndexError
      （openpyxl read_only 模式在缺少 dimension 记录时行宽可能不齐）。
    """
    rows = []
    for row in row_iter:
        if not any(c is not None and str(c).strip() != "" for c in row):
            continue
        if width is not None and len(row) < width:
            row = tuple(row) + (None,) * (width - len(row))
        rows.append(row)
        if len(rows) > limit:
            raise ImportTooLarge(limit)
    return rows


def open_xlsx_readonly(file_obj):
    """以 read_only 流式模式打开上传的 .xlsx，返回 (workbook, worksheet)。

    只读流式模式不会在内存里构建整棵单元格树，因此内存开销与文件行数基本无关。
    调用方用完必须 wb.close()（建议放 finally）。
    """
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(file_obj.read()), data_only=True, read_only=True)
    return wb, wb.active


def iter_xlrd_rows(sheet, start=1):
    """惰性迭代 xlrd 工作表的数据行（.xls 无流式 API，但至少不再复制一份完整行列表）。"""
    for ri in range(start, sheet.nrows):
        yield sheet.row_values(ri)


def make_cell_value(headers, all_rows):
    """Excel 导入取值器：按表头名取指定行单元格（去空格；表头不存在返回 None）。

    2026-10-02 交付清理：合并 meters.py / tenants.py 导入路由里逐字重复的
    局部 cv() 闭包定义（AST 完全一致），行为不变。
    """
    def cv(ri, header):
        if header not in headers:
            return None
        v = all_rows[ri][headers.index(header)]
        return str(v).strip() if v is not None else ""
    return cv


# ---- 环状导入的绑定位置（见 core/auth_store.py 文末注释）：必须在所有定义之后 ----
# 会话有效性校验需要回查 users 表；此处只绑定模块对象，实际取表发生在运行期。
from core import web_data as _wd  # noqa: E402
