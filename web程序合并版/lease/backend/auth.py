# -*- coding: utf-8 -*-
"""
租赁合同管理系统 Web 版 - 认证模块

- JWT 登录认证（PyJWT）
- 密码哈希/验证（PBKDF2，兼容原桌面版存量格式）
- 用户管理（增删改查）
- 角色权限（管理员/操作员）
"""
import os
import re
import time
import hmac
import hashlib
import base64
from datetime import datetime, timedelta
from typing import Optional, Tuple

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from db_utils import DatabaseUtils
from operation_logger import record_operation

# ---------------------------------------------------------------- 配置
# 2026-10-01（第二批 · 密钥治理，对应评测 P1-1）：
# JWT 签名密钥**不再落 config.json**。config.json 是随部署包/备份到处流转的文件，
# 密钥躺在里面 = 把「签发任意身份」的能力一起分发出去（拿到目录即可离线伪造 admin token，
# 验签必过）。改为：环境变量 > 独立密钥文件（尽力 600）> 历史值自动迁移。
LEASE_SECRET_FILE_ENV = "LEASE_WEB_SECRET_FILE"
LEASE_SECRET_FILENAME = ".lease_secret"


def _secret_file_path(cfg_path: Optional[str] = None) -> str:
    """独立密钥文件路径：显式环境变量优先，否则放在 config.json 同目录下。"""
    env_path = (os.environ.get(LEASE_SECRET_FILE_ENV) or "").strip()
    if env_path:
        return env_path
    base = (os.path.dirname(os.path.abspath(cfg_path)) if cfg_path
            else os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, LEASE_SECRET_FILENAME)


def _auth_log(msg: str) -> None:
    """日志尽力而为：日志模块本身不可用时不影响认证流程。"""
    try:
        from logger_module import log_warning
        log_warning(msg)
    except Exception:
        # 有意静默：本函数就是"日志兜底"，日志模块自身不可用时不能再记日志（会递归）。
        pass


def _write_secret_file(path: str, key: str) -> None:
    """原子写入独立密钥文件，并尽力收紧到 600（Windows 上 chmod 语义有限，失败不阻断）。"""
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(key)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except Exception as e:
        # 权限没设上意味着密钥文件可能被同机其它账号读到 —— 属安全风险，必须留痕。
        _auth_log(f"设置密钥文件权限失败（该文件可被其它用户读取）: {path}: {e}")


def _drop_legacy_secret(cfg_path: str) -> None:
    """兜底清理：密钥已独立存放后，config.json 里就不该再出现 secret_key。

    覆盖「上一次迁移写密钥文件成功、但改写 config.json 那一步失败」的场景——
    否则后续每次启动都会走「读密钥文件」分支直接 return，历史密钥永久留在配置里，
    密钥治理等于没做干净。任何失败都只告警，不影响认证。
    """
    if not cfg_path or not os.path.isfile(cfg_path):
        return
    import json as _json
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _json.load(f)
        if not cfg.get("secret_key"):
            return
        cfg.pop("secret_key", None)
        with open(cfg_path, "w", encoding="utf-8") as f:
            _json.dump(cfg, f, ensure_ascii=False, indent=2)
        _auth_log(f"auth: 已从 {cfg_path} 移除历史遗留的 JWT 密钥（改用独立密钥文件）")
    except Exception as e:
        _auth_log(f"auth: 清理 config.json 中遗留 JWT 密钥失败（token 不受影响，建议手工清理）: {e}")


def _load_secret_key() -> str:
    """加载 JWT 签名密钥（安全整改 2026-09-02 + 2026-10-01 第二批密钥治理）。

    优先级：
      1. 环境变量 LEASE_WEB_SECRET —— 部署时最推荐（不进任何文件）
      2. 环境变量 LEASE_WEB_SECRET_FILE 指向的密钥文件
      3. <config.json 同目录>/.lease_secret 独立密钥文件（首次自动生成，尽力 600）
      4. 历史遗留：config.json["secret_key"] —— 读到后**自动迁移**到独立文件并从
         config.json 删除；迁移沿用旧值，因此现有登录 token 不会失效
    全都拿不到时 fail-fast 拒绝启动（沿用原行为，防止使用可预测默认密钥被伪造 token）。

    手动轮换：删除 .lease_secret 后重启（所有 token 立即失效，需重新登录，属预期）；
    或直接设置环境变量 LEASE_WEB_SECRET。
    """
    env_key = (os.environ.get("LEASE_WEB_SECRET") or "").strip()
    if env_key:
        # 用环境变量时也顺手清理 config.json 里的历史遗留密钥（只在真正存在时才写盘）
        _drop_legacy_secret(os.environ.get("LEASE_CONFIG_PATH") or "")
        return env_key

    cfg_path = os.environ.get("LEASE_CONFIG_PATH") or ""
    cfg_ok = bool(cfg_path) and os.path.isfile(cfg_path)
    key_file = _secret_file_path(cfg_path if cfg_ok else None)

    # 2/3) 独立密钥文件
    try:
        if os.path.isfile(key_file):
            with open(key_file, "r", encoding="utf-8") as f:
                file_key = f.read().strip()
            if file_key:
                _drop_legacy_secret(cfg_path)
                return file_key
    except Exception as e:
        _auth_log(f"auth: 读取 JWT 密钥文件失败（{key_file}）: {e}")

    if not cfg_ok:
        raise RuntimeError(
            "JWT 签名密钥未配置：请设置环境变量 LEASE_WEB_SECRET "
            "（32+ 位随机字符串），或确保 LEASE_CONFIG_PATH 指向项目 config.json。"
        )

    # 4) 从 config.json 迁移（或全新生成到独立文件）
    import json as _json
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = _json.load(f)
    except Exception as e:
        raise RuntimeError(
            "JWT 签名密钥未配置且无法读取 config.json：请设置环境变量 LEASE_WEB_SECRET "
            f"（32+ 位随机字符串）。详情: {e}"
        )

    legacy = str(cfg.get("secret_key") or "").strip()
    new_key = legacy or os.urandom(48).hex()   # 96 hex chars (~48 bytes entropy)
    try:
        _write_secret_file(key_file, new_key)
    except Exception as e:
        raise RuntimeError(
            "JWT 签名密钥未配置且无法写入独立密钥文件：请设置环境变量 LEASE_WEB_SECRET "
            f"（32+ 位随机字符串），或检查目录可写性。详情: {e}"
        )

    if legacy:
        _auth_log(f"auth: JWT 密钥已迁移到独立文件 {key_file} 并从 config.json 移除"
                  f"（沿用原密钥，现有登录 token 不失效）")
    else:
        _auth_log(f"auth: 已在 {key_file} 生成随机 JWT 密钥"
                  f"（重启后登录 token 将失效，需重新登录）")
    _drop_legacy_secret(cfg_path)
    return new_key

SECRET_KEY = _load_secret_key()
ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = 12

bearer_scheme = HTTPBearer(auto_error=False)

# 登录失败锁定（对齐原版 user_auth.py LoginDialog 行为：连续失败锁定 lockout_time 秒）
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 60
_login_attempts = {}   # username -> {"count": n, "lock_until": ts}


def _check_login_locked(username: str) -> Optional[int]:
    """返回剩余锁定秒数；未锁定返回 None"""
    rec = _login_attempts.get(username)
    if not rec:
        return None
    if rec.get("lock_until") and time.time() < rec["lock_until"]:
        return int(rec["lock_until"] - time.time()) + 1
    return None


def _record_login_failure(username: str) -> Optional[int]:
    """记录一次失败，返回剩余锁定秒数（若触发锁定）"""
    now = time.time()
    rec = _login_attempts.get(username, {"count": 0, "lock_until": 0})
    rec["count"] = rec.get("count", 0) + 1
    if rec["count"] >= LOGIN_MAX_ATTEMPTS:
        rec["lock_until"] = now + LOGIN_LOCKOUT_SECONDS
        rec["count"] = 0
    _login_attempts[username] = rec
    if rec["lock_until"] and time.time() < rec["lock_until"]:
        return int(rec["lock_until"] - time.time()) + 1
    return None


def _clear_login_failures(username: str) -> None:
    _login_attempts.pop(username, None)


# ---------------------------------------------------------------- 密码工具
class PasswordUtils:
    """密码工具类 - PBKDF2-HMAC-SHA256（与原桌面版一致，兼容存量哈希）"""

    _PBKDF2_ITERATIONS = 210000
    _PREFIX = 'pbkdf2$'

    @staticmethod
    def hash_password(password):
        salt = os.urandom(16)
        dk = hashlib.pbkdf2_hmac(
            'sha256', str(password).encode('utf-8'), salt, PasswordUtils._PBKDF2_ITERATIONS
        )
        return (f"{PasswordUtils._PREFIX}{PasswordUtils._PBKDF2_ITERATIONS}$"
                f"{base64.b64encode(salt).decode('ascii')}$"
                f"{base64.b64encode(dk).decode('ascii')}")

    @staticmethod
    def verify_password(plain_password, hashed_password):
        if not hashed_password:
            return False
        if hashed_password.startswith(PasswordUtils._PREFIX):
            try:
                _, iterations_s, salt_b64, hash_b64 = hashed_password.split('$')
                iterations = int(iterations_s)
                salt = base64.b64decode(salt_b64)
                expected = base64.b64decode(hash_b64)
                dk = hashlib.pbkdf2_hmac(
                    'sha256', str(plain_password).encode('utf-8'), salt, iterations
                )
                return hmac.compare_digest(dk, expected)
            except Exception:
                return False
        if ':' in hashed_password:
            stored_hash, salt = hashed_password.split(':', 1)
            hash_obj = hashlib.md5((str(plain_password) + salt).encode('utf-8'))
            return hmac.compare_digest(hash_obj.hexdigest(), stored_hash)
        return hmac.compare_digest(str(plain_password), hashed_password)

    @staticmethod
    def needs_rehash(hashed_password):
        return not (hashed_password and hashed_password.startswith(PasswordUtils._PREFIX))


# ---------------------------------------------------------------- Token
def _password_signature(hashed_password: str) -> str:
    """密码哈希特征值：写入 token，改密后旧 token 立即失效（P1-1，2026-09-11）"""
    try:
        return hashlib.sha256(str(hashed_password or "").encode("utf-8")).hexdigest()[:16]
    except Exception:
        return ""


def create_token(user_id: int, username: str, role: str, password_hash: str = "") -> str:
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "pwd": _password_signature(password_hash),
        "exp": datetime.utcnow() + timedelta(hours=TOKEN_EXPIRE_HOURS),
        "iat": datetime.utcnow(),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except Exception:
        return None


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> dict:
    """FastAPI 依赖：解析当前登录用户。

    P1-1（2026-09-11）：除验签外，还回查 users 表确认账号仍存在，
    并比对密码版本签名 —— 删除账号 / 改密码后旧 token 立即失效。
    """
    if credentials is None:
        raise HTTPException(status_code=401, detail="未登录")
    payload = decode_token(credentials.credentials)
    if payload is None:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    try:
        user_id = int(payload.get("sub", 0))
    except (TypeError, ValueError):
        user_id = 0
    if user_id <= 0:
        raise HTTPException(status_code=401, detail="登录状态无效，请重新登录")
    user = _get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="账号不存在或已被删除，请重新登录")
    if not hmac.compare_digest(str(payload.get("pwd", "")), _password_signature(user["password"])):
        raise HTTPException(status_code=401, detail="密码已变更，请重新登录")
    return {
        "user_id": user["id"],
        "username": user["username"],
        "role": user["role"],
    }


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """FastAPI 依赖：要求管理员权限"""
    if user["role"] != "管理员":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


# ---------------------------------------------------------------- 用户数据访问
def _get_user_by_username(username: str) -> Optional[dict]:
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return None
        cursor = DatabaseUtils.execute_query(
            conn, "SELECT id, username, password, role FROM users WHERE username = ?", (username,)
        )
        row = cursor.fetchone() if cursor else None
        if row is None:
            return None
        return {"id": row[0], "username": row[1], "password": row[2], "role": row[3]}
    except Exception:
        return None
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def _get_user_by_id(user_id: int) -> Optional[dict]:
    """按 id 查用户（token 校验用，P1-1：确认账号仍存在且密码未变更）"""
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return None
        cursor = DatabaseUtils.execute_query(
            conn, "SELECT id, username, password, role FROM users WHERE id = ?", (user_id,)
        )
        row = cursor.fetchone() if cursor else None
        if row is None:
            return None
        return {"id": row[0], "username": row[1], "password": row[2], "role": row[3]}
    except Exception:
        return None
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def _upgrade_password_hash(username: str, hashed: str) -> None:
    """登录成功后自动升级旧格式密码哈希为 PBKDF2"""
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return
        DatabaseUtils.execute_query(
            conn, "UPDATE users SET password = ? WHERE username = ?", (hashed, username)
        )
        conn.commit()
    except Exception as e:
        try:
            from logger_module import log_warning
            log_warning(f"账号 {username} 密码哈希升级写入失败（下次登录将重试）: {e}")
        except Exception:
            # 有意静默：上面刚写过日志，此处失败说明日志链路不可用，再记只会递归。
            pass
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def verify_current_password(username: str, password: str) -> bool:
    """验证当前用户密码（系统设置访问用；不记录登录日志、不触发失败锁定）"""
    if not username or not password:
        return False
    user = _get_user_by_username(username)
    if user is None:
        return False
    return PasswordUtils.verify_password(password, user["password"])


# ---------------------------------------------------------------- 登录/登出
def do_login(username: str, password: str) -> Tuple[bool, dict]:
    """验证登录。返回 (是否成功, 结果字典)"""
    if not username or not password:
        return False, {"error": "用户名和密码不能为空"}

    # 登录失败锁定（对齐原版 LoginDialog.startLockTimer / isLocked）
    locked = _check_login_locked(username)
    if locked:
        return False, {"error": f"登录失败次数过多，请 {locked} 秒后再试"}

    user = _get_user_by_username(username)
    if user is None:
        _record_login_failure(username)
        record_operation(username=username, operation_module="登录", operation_content="用户登录",
                         operation_result="失败", detail="用户不存在")
        return False, {"error": "用户名或密码错误"}

    if not PasswordUtils.verify_password(password, user["password"]):
        remaining = _record_login_failure(username)
        record_operation(user_id=user["id"], username=username, operation_module="登录",
                         operation_content="用户登录", operation_result="失败", detail="密码错误")
        if remaining:
            return False, {"error": f"登录失败次数过多，请 {remaining} 秒后再试"}
        return False, {"error": "用户名或密码错误"}

    # 登录成功：清除失败计数
    _clear_login_failures(username)

    # 自动升级旧密码格式（升级后用新哈希生成 token 签名，避免刚登录即失效）
    current_hash = user["password"]
    if PasswordUtils.needs_rehash(current_hash):
        # R-10：检测到旧格式（md5/明文）密码，留审计告警——升级虽自动完成，但说明该账号
        # 自桌面版迁移后从未改过密码，建议提醒用户修改
        try:
            from logger_module import log_warning
            log_warning(f"账号 {username} 使用旧格式密码（md5/明文兼容分支），已自动升级为 PBKDF2；建议提醒其修改密码")
        except Exception:
            # 有意静默：审计告警写入失败不影响登录主流程，且此处正处在日志链路上。
            pass
        try:
            new_hash = PasswordUtils.hash_password(password)
            _upgrade_password_hash(username, new_hash)
            current_hash = new_hash
        except Exception as e:
            try:
                from logger_module import log_error
                log_error(f"账号 {username} 密码哈希升级失败: {e}")  # Q-01 抽查整改：不再静默吞掉
            except Exception:
                # 有意静默：同上，异常已由外层的错误提示兜住，这里只负责不让日志失败打断登录。
                pass

    token = create_token(user["id"], username, user["role"], current_hash)
    record_operation(user_id=user["id"], username=username, operation_module="登录",
                     operation_content="用户登录", operation_result="成功", detail="登录成功")
    return True, {
        "token": token,
        "user": {"id": user["id"], "username": username, "role": user["role"]},
    }


def do_logout(user: dict) -> None:
    try:
        record_operation(user_id=user.get("user_id"), username=user.get("username"),
                         operation_module="登录", operation_content="用户退出",
                         operation_result="成功", detail="退出登录")
    except Exception as e:
        # 记录失败不影响登出，但必须留痕：否则"谁在什么时候退出"会在审计里断档。
        _auth_log(f"记录退出登录操作日志失败: {e}")


# ---------------------------------------------------------------- 账号校验
# 校验下沉（第三批 · Task #18）：角色白名单与密码强度统一在此把关。
# 原先 change_password 单独校验密码、add_user 与 update_user 完全不校验，
# 导致「管理员新增/重置账号」可以设成 "1" 这类弱口令 —— 同一条规则三处两套标准。
VALID_ROLES = ("管理员", "操作员")
PASSWORD_MIN_LEN = 8
# PBKDF2 没有 bcrypt 的 72 字节截断问题，但同样需要上限：
# 否则超长"密码"会让 210000 轮 PBKDF2 变成廉价的 CPU 耗尽手段。
PASSWORD_MAX_BYTES = 128


def validate_password_strength(password: str, field: str = "密码") -> Optional[str]:
    """密码强度校验：通过返回 None，不通过返回中文错误说明。

    与 water 侧 core/web_data.py 的 check_password 保持同一口径，
    便于两套系统对外用同一套说法解释密码规则。
    """
    if not password:
        return f"{field}不能为空"
    if len(password) < PASSWORD_MIN_LEN:
        return f"{field}长度至少为{PASSWORD_MIN_LEN}个字符！"
    if not re.search(r'[A-Za-z]', password) or not re.search(r'[0-9]', password):
        return f"{field}必须包含字母和数字！"
    if len(str(password).encode("utf-8")) > PASSWORD_MAX_BYTES:
        return f"{field}过长（UTF-8 编码后不得超过 {PASSWORD_MAX_BYTES} 字节）"
    return None


# ---------------------------------------------------------------- 改密
def change_password(username: str, old_password: str, new_password: str) -> Tuple[bool, str]:
    user = _get_user_by_username(username)
    if user is None:
        return False, "用户不存在"
    if not PasswordUtils.verify_password(old_password, user["password"]):
        return False, "原密码错误"
    # 密码强度校验（统一走 validate_password_strength，与 water 侧同一口径；
    # 规则对齐原版 PasswordChangeDialog.onChangeClick：≥8 字符且含字母和数字）
    err = validate_password_strength(new_password, "新密码")
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "数据库连接失败"
        cur = DatabaseUtils.execute_query(
            conn, "UPDATE users SET password = ? WHERE username = ?",
            (PasswordUtils.hash_password(new_password), username)
        )
        if cur is None:
            return False, "修改密码失败"
        conn.commit()
        record_operation(user_id=user["id"], username=username, operation_module="系统设置",
                         operation_content="修改密码", operation_result="成功")
        return True, "密码修改成功"
    except Exception as e:
        return False, f"修改密码失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


# ---------------------------------------------------------------- 用户管理（管理员）
def list_users() -> list:
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return []
        cursor = DatabaseUtils.execute_query(conn, "SELECT id, username, role FROM users ORDER BY id")
        rows = cursor.fetchall() if cursor else []
        return [{"id": r[0], "username": r[1], "role": r[2]} for r in rows]
    except Exception:
        return []
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def add_user(username: str, password: str, role: str) -> Tuple[bool, str]:
    if not username or not password:
        return False, "用户名和密码不能为空"
    if role not in VALID_ROLES:
        return False, f"角色无效（只能是：{'/'.join(VALID_ROLES)}）"
    # 校验下沉（Task #18）：新增账号同样要过密码强度 ——
    # 此前只有"自助改密"校验，管理员新增账号可以设成 "1"。
    err = validate_password_strength(password)
    if err:
        return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "数据库连接失败"
        cur = DatabaseUtils.execute_query(
            conn, "INSERT INTO users (username, password, role) VALUES (?, ?, ?)",
            (username, PasswordUtils.hash_password(password), role)
        )
        if cur is None:
            return False, "添加用户失败（用户名可能已存在）"
        conn.commit()
        record_operation(username=username, operation_module="系统设置", operation_content="添加用户",
                         operation_result="成功", detail=f"用户名: {username}, 角色: {role}")
        return True, "用户添加成功"
    except Exception as e:
        try:
            from logger_module import log_error
            log_error(f"add_user 数据库异常: {e}")
        except Exception:
            # 有意静默：真实异常已通过上层错误提示返回给用户，这里只避免日志失败遮盖它。
            pass
        return False, "添加用户失败（用户名可能已存在），详情见服务日志"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def update_user(username: str, role: Optional[str] = None, new_password: Optional[str] = None,
                enforce_password_policy: bool = True) -> Tuple[bool, str]:
    """更新用户角色 / 密码。

    enforce_password_policy=False 仅供本机救援脚本 reset_admin_password.py 使用
    （该脚本需要把密码设成用户指定的任意值），对外接口一律保持默认 True。
    """
    # 校验下沉（Task #18）：角色白名单 + 密码强度。
    # 注意此前 update_user 两条都没校验，而 add_user 至少校验了角色 —— 管理员
    # 可以绕过新增流程，直接"更新"出一个非法角色或弱口令账号。
    if role and role not in VALID_ROLES:
        return False, f"角色无效（只能是：{'/'.join(VALID_ROLES)}）"
    if new_password and enforce_password_policy:
        err = validate_password_strength(new_password, "新密码")
        if err:
            return False, err
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "数据库连接失败"
        if new_password:
            cur = DatabaseUtils.execute_query(
                conn, "UPDATE users SET password = ? WHERE username = ?",
                (PasswordUtils.hash_password(new_password), username)
            )
            if cur is None:
                return False, "更新用户失败"
        if role:
            cur = DatabaseUtils.execute_query(
                conn, "UPDATE users SET role = ? WHERE username = ?", (role, username)
            )
            if cur is None:
                return False, "更新用户失败"
        conn.commit()
        record_operation(username=username, operation_module="系统设置", operation_content="更新用户",
                         operation_result="成功")
        return True, "用户更新成功"
    except Exception as e:
        try:
            from logger_module import log_error
            log_error(f"update_user 数据库异常: {e}")
        except Exception:
            # 有意静默：同上。
            pass
        return False, "更新用户失败（数据库异常），详情见服务日志"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)


def delete_user(username: str, current_username: str) -> Tuple[bool, str]:
    if username == current_username:
        return False, "不能删除当前登录用户"
    conn = None
    try:
        conn = DatabaseUtils.get_connection()
        if not conn:
            return False, "数据库连接失败"
        DatabaseUtils.execute_query(conn, "DELETE FROM users WHERE username = ?", (username,))
        conn.commit()
        record_operation(username=username, operation_module="系统设置", operation_content="删除用户",
                         operation_result="成功")
        return True, "用户删除成功"
    except Exception as e:
        return False, f"删除用户失败: {str(e)}"
    finally:
        if conn:
            DatabaseUtils.close_connection(conn)
