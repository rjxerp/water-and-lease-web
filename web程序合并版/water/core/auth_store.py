# -*- coding: utf-8 -*-
"""登录失败限速与用户账号

第三批 · Task #20：从 `core/web_data.py` **零行为变更**抽取（纯搬运，函数体逻辑一字未改）。

登录失败限速与用户账号 —— 登录失败滑动窗口计数（账号 / 账号+IP / IP 三维度）与 users 表的增删改查、口令校验与改密。

抽取约定（改动前必读，否则会静默改变行为）：
  1. 函数体逐字搬运，只把「仍留在 web_data.py 里的名字」写成 `_wd.<name>`，**运行期**才查表。
     这样 `wd.DB_PATH = <副本>` 这类在测试里对 web_data **模块属性**的重新赋值依然生效
     （若在导入期把值拷进来，后续赋值就传导不到本模块）。
  2. 共享可变状态（`_login_lock` / `_maintenance` / `_write_lock` / `_last_status_refresh`
     / `DB_PATH` / `BACKUP_DIR` 等）**一律留在 web_data.py**，本模块只引用 ——
     尤其锁对象必须全局唯一，否则 `with lock:` 会各锁各的、完全失效。
  3. 公共入口由 web_data.py 末尾统一 re-export，
     `from core import web_data as wd; wd.xxx(...)` 的调用方式与导入路径保持不变。
  4. `from core import web_data as _wd` 绑定放在**文件末尾**（见文末注释）：
     这样无论先 import web_data 还是先 import 本模块，环状导入都不会撞上
     「半初始化模块缺属性」。
"""
import time
import sqlite3

def _login_scopes(username, ip):
    """返回需要分别计数的 (scope_key, username, ip) 列表。

    scope_key 形如 pair:admin@127.0.0.1 / ip:127.0.0.1 / acct:admin，
    账号名统一转小写，避免 Admin / ADMIN 绕过计数。
    """
    out = []
    u = (username or "").strip().lower()
    dip = (ip or "").strip()
    if u and dip:
        out.append((f"pair:{u}@{dip}", username, dip))
    if dip:
        out.append((f"ip:{dip}", username, dip))
    if u:
        out.append((f"acct:{u}", username, dip))
    return out


def _login_limit_of(scope_key):
    kind = scope_key.split(":", 1)[0]
    return {"pair": _wd.MAX_LOGIN_ATTEMPTS,
            "ip": _wd.MAX_LOGIN_ATTEMPTS_IP,
            "acct": _wd.MAX_LOGIN_ATTEMPTS_ACCOUNT}.get(kind, _wd.MAX_LOGIN_ATTEMPTS)


def _login_conn():
    """限速专用的短连接：不与请求级连接混用，避免把限速失败牵连进业务事务。"""
    conn = sqlite3.connect(_wd.DB_PATH, timeout=5)
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def login_lock_status(username, ip=None):
    """返回 (locked: bool, retry_after_seconds: int, reason: str)。

    命中任一维度上限即视为锁定；retry_after 为「最早一条仍在窗口内的失败记录」过期所需秒数。
    数据库异常时**放行**（fail-open）并记 warning：登录本身也依赖这个库，
    库不可用时用户本来也登不进来，此处再拦一次只会制造更难排查的故障。
    """
    scopes = _login_scopes(username, ip)
    if not scopes:
        return False, 0, ""
    now = time.time()
    cutoff = now - _wd.LOGIN_WINDOW_SECONDS
    keys = [k for k, _u, _i in scopes]
    try:
        conn = _login_conn()
        try:
            counts = {}
            for k in keys:
                row = conn.execute(
                    "SELECT COUNT(*) FROM login_attempts WHERE scope = ? AND attempt_time >= ?",
                    (k, cutoff)).fetchone()
                counts[k] = row[0] if row else 0
            row = conn.execute(
                "SELECT MIN(attempt_time) FROM login_attempts WHERE scope IN (%s) AND attempt_time >= ?"
                % ",".join("?" * len(keys)),
                tuple(keys) + (cutoff,)).fetchone()
            oldest = (row[0] if row and row[0] else now)
        finally:
            conn.close()
    except Exception as e:
        _wd.logger.warning("登录限速状态读取失败，本次放行（fail-open）: %s", e)
        return False, 0, ""

    for k in keys:
        if counts.get(k, 0) >= _login_limit_of(k):
            retry = max(1, int(round(oldest + _wd.LOGIN_WINDOW_SECONDS - now)))
            minutes = max(1, retry // 60 + (1 if retry % 60 else 0))
            kind = k.split(":", 1)[0]
            what = {"pair": "该账号在当前网络", "ip": "当前网络", "acct": "该账号"}.get(kind, "该账号")
            return True, retry, f"登录失败次数过多，{what}已被临时限制，请约 {minutes} 分钟后再试"
    return False, 0, ""


def is_login_locked(username, ip=None):
    """兼容旧签名：只关心是否处于锁定冷却期。"""
    return login_lock_status(username, ip)[0]


def register_login_failure(username, ip=None):
    """记录一次登录失败（账号/账号+IP/IP 三个维度各记一条），并顺带清理过期记录。"""
    scopes = _login_scopes(username, ip)
    if not scopes:
        return
    now = time.time()
    with _wd._login_lock:
        try:
            conn = _login_conn()
            try:
                conn.execute("DELETE FROM login_attempts WHERE attempt_time < ?",
                             (now - _wd.LOGIN_WINDOW_SECONDS,))
                conn.executemany(
                    "INSERT INTO login_attempts (scope, username, ip, attempt_time) VALUES (?,?,?,?)",
                    [(k, u, i, now) for k, u, i in scopes])
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            # 计数写入失败不阻断登录流程，但要留痕（旧实现是无声吞掉）
            _wd.logger.warning("登录失败计数写入失败（不影响登录流程）: %s", e)


def reset_login_failure(username, ip=None):
    """登录成功：清除该账号维度的失败计数。

    刻意**不清** IP 维度：同一出口 IP 若同时在扫多个账号，不该因为其中一个账号
    登录成功就把这条线索抹掉（IP 维度只按窗口自然老化）。
    """
    u = (username or "").strip().lower()
    if not u:
        return
    with _wd._login_lock:
        try:
            conn = _login_conn()
            try:
                conn.execute("DELETE FROM login_attempts WHERE scope = ?", (f"acct:{u}",))
                if ip:
                    conn.execute("DELETE FROM login_attempts WHERE scope = ?",
                                 (f"pair:{u}@{(ip or '').strip()}",))
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            _wd.logger.warning("登录失败计数清除失败（不影响登录流程）: %s", e)


def list_users(page=None, size=None):
    return _wd._paginate("SELECT id, username, role, status, create_time, update_time FROM users ORDER BY id", (), page, size)


def get_user_by_username(username):
    return _wd.fetch_one("SELECT * FROM users WHERE username = ?", (username,))


def get_user_by_id(user_id):
    """按主键取用户行（会话有效性校验用）。

    走 users 表主键索引（id INTEGER PRIMARY KEY），不是全表扫描 ——
    这条查询每个已登录请求都要跑一次，索引命中是它能上线的前提。

    返回 None 表示「库里没有这一行」（账号被删除）；查询异常向上抛，
    由调用方区分「账号没了」与「数据库暂时读不出来」——两者的处置不同。
    """
    return _wd.fetch_one(
        "SELECT id, username, role, status, password FROM users WHERE id = ?",
        (user_id,))


def password_signature(password_hash):
    """口令哈希的轻量签名（对齐 lease 侧 auth._password_signature 的做法）。

    只取 sha256 前 16 位十六进制：会话里放的是**摘要**而非哈希本身，
    拿到会话 Cookie 也无法反推口令哈希。
    """
    import hashlib
    try:
        return hashlib.sha256(str(password_hash or "").encode("utf-8")).hexdigest()[:16]
    except Exception:
        return ""


def verify_user(username, password):
    """验证登录：bcrypt 校验；兼容纯文本密码（老库）"""
    user = get_user_by_username(username)
    if not user:
        return None, "用户名或密码错误"
    if user["status"] != "启用":
        return None, "该账号已被禁用"
    try:
        import bcrypt
        ok = bcrypt.checkpw(password.encode(), user["password"].encode())
    except Exception as e:
        # S7：bcrypt 不可用（如依赖缺失）时静默回退明文比较会无声削弱认证强度；
        # 改为显式记录告警，便于发现环境异常，但仍保留兼容老库明文口令的回退行为。
        _wd.logger.warning("bcrypt 校验不可用，回退明文比较（%s）: %s", username, e)
        ok = (user["password"] == password)
    if not ok:
        return None, "用户名或密码错误"
    return user, None


def create_user(username, password, role, status="启用"):
    _wd._check_len(username, "用户名")
    _wd._check_len(role, "角色")
    _wd._check_len(status, "状态")
    # 校验下沉（Task #18）：角色/状态改枚举白名单 + 密码强度（含 bcrypt 72 字节上限）
    role = _wd._check_enum(role, "角色", _wd.ROLE_WHITELIST, default="抄表员")
    status = _wd._check_enum(status, "状态", _wd.USER_STATUS_WHITELIST, default="启用")
    _wd.check_password(password)
    import bcrypt
    hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    try:
        return _wd.execute(
            "INSERT INTO users (username, password, role, status) VALUES (?,?,?,?)",
            (username, hashed, role, status),
        )
    except sqlite3.IntegrityError:
        return None


def update_user(user_id, role, status):
    _wd._check_len(role, "角色")
    _wd._check_len(status, "状态")
    # 校验下沉（Task #18）：角色/状态改枚举白名单
    role = _wd._check_enum(role, "角色", _wd.ROLE_WHITELIST, default="抄表员")
    status = _wd._check_enum(status, "状态", _wd.USER_STATUS_WHITELIST, default="启用")
    _wd.execute("UPDATE users SET role=?, status=?, update_time=CURRENT_TIMESTAMP WHERE id=?", (role, status, user_id))


def reset_password(user_id, new_password):
    # 校验下沉（Task #18）：管理员重置他人密码同样受强度策略约束
    _wd.check_password(new_password, "新密码")
    import bcrypt
    hashed = bcrypt.hashpw(new_password.encode(), bcrypt.gensalt()).decode()
    _wd.execute("UPDATE users SET password=?, update_time=CURRENT_TIMESTAMP WHERE id=?", (hashed, user_id))


def delete_user(user_id):
    _wd.execute("DELETE FROM users WHERE id=?", (user_id,))


def change_own_password(username, old_password, new_password):
    """当前登录用户自助修改本人密码。返回 (ok, msg)。

    背景：系统原本只有「管理员重置他人密码」，没有自助改密入口；
    一旦启用「弱口令强制提示改密」，普通用户就会被锁在门外，故一并补齐。

    规则：必须提供正确的原密码；新密码需满足统一的强度策略
    （≥8 位且同时包含字母与数字，见 check_password）；新旧密码不能相同。
    """
    user = get_user_by_username(username)
    if not user:
        return False, "用户不存在，请重新登录后再试"
    if not old_password:
        return False, "请输入当前密码"
    try:
        import bcrypt
        ok = bcrypt.checkpw(old_password.encode(), user["password"].encode())
    except Exception as e:
        _wd.logger.warning("bcrypt 校验不可用，回退明文比较（%s）: %s", username, e)
        ok = (user["password"] == old_password)
    if not ok:
        return False, "当前密码不正确"
    if not new_password:
        return False, "新密码不能为空"
    try:
        _wd.check_password(new_password, "新密码")
    except ValueError as e:
        return False, str(e)
    if new_password == old_password:
        return False, "新密码不能与当前密码相同"
    reset_password(user["id"], new_password)
    return True, "密码修改成功"


# ---- 环状导入的绑定位置（见文件头「抽取约定」第 4 条）：必须在所有定义之后 ----
from core import web_data as _wd  # noqa: E402
