# -*- coding: utf-8 -*-
"""第三批 Task #21：lease 侧 JWT 攻击面 + 合同附件路径穿越 回归测试。

评测报告第三批第 3 条「测试补齐（按风险排序）」的前两项：
  JWT 篡改 / 过期 / alg=none → 附件路径穿越
（导出公式注入由 test_pdf_security.py / water 侧 verify_excel_export.py 覆盖；
  权限矩阵由 test_security_hardening.py 与 water 侧 verify_permissions.py 覆盖。）

覆盖：
  [A] JWT 攻击面 —— 以下 token 一律必须 401，绝不能当成登录态放行：
        签名被篡改 / 已过期 / alg=none（无签名）/ alg=none + 假签名 /
        用错误密钥签名 / 密码签名位不符（改密后旧 token）/ 账号已删除 / 空串 / 乱码
      以及 1 个反向对照：服务端真实签发的 token 必须能通过（否则是"全拒"假阳性）。
  [B] 附件路径穿越 —— /api/contracts/attachment/file 的 path 参数：
        相对穿越（正反斜杠）/ 绝对路径 / URL 编码穿越 / 指向目录本身 / 空值
        一律 4xx，绝不回文件内容；目录内的合法文件仍可正常下载（反向对照）。
      另含上传文件名清洗 _safe_attach_name 的纯函数单测。

隔离方案：与 test_security_hardening.py 相同 —— 复制库副本 + 隔离 config.json，
正式库全程只读；附件探针文件建在真实 contract_files 下的 __test_probe__/ 目录，
atexit 时整体删除。
"""
import os
import sys
import json
import shutil
import sqlite3
import base64
import hashlib
import atexit

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)
sys.path.insert(0, BASE)
from test_support import make_test_copy, purge_test_dir, resolve_source_db, skip_exit  # noqa: E402

# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _xxx_test/ —— 仓库内目录删除会走安全删除中间件，被占用时删不掉且被静默吞掉，
# 残留的 config.json / .db 会让下一轮读到别的库、撞 UNIQUE 约束 → 随机红。
# mkdtemp 每次都是全新目录，天然无残留。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="jwt_test_")


def _cleanup():
    # 先释放连接池，否则 Windows 下打开的 .db 文件删不掉
    try:
        import db_utils as _du
        for _c in list(getattr(_du.DatabaseUtils, "_connection_pool", [])):
            try:
                _du.DatabaseUtils.close_connection(_c)
            except Exception:
                pass
    except Exception:
        pass
    purge_test_dir(TEST_DIR)
    # 附件探针目录（建在真实 contract_files 下，测试结束必须清掉）
    # 注意：本文件在导入早期就可能失败退出，PROBE_DIR 未必已赋值，必须兜底
    _pd = globals().get("PROBE_DIR")
    if _pd:
        shutil.rmtree(_pd, ignore_errors=True)


# ---- 数据源隔离（与 test_security_hardening.py 同一套姿势）----
sys.path.insert(0, BASE)

_src = resolve_source_db()
if not _src:
    skip_exit("找不到可用数据库源（Data/ 与 backup/ 均不可用），本套件跳过")

os.makedirs(TEST_DIR, exist_ok=True)
atexit.register(_cleanup)

TMP_DB = os.path.join(TEST_DIR, "jwt.db")
# 2026-11-20 修复：改用 test_support.make_test_copy（backup API 复制 + 先清残留），
# 与 test_web_api.py 保持一致。
# shutil.copy2 只搬主文件、丢掉 -wal 里的数据，且与残留旧 -wal 组合会 salt 不匹配
# → SQLite 判库 malformed → 用例成片失败。
_copy_err = make_test_copy(_src, TMP_DB)
if _copy_err:
    print("  [ERROR] %s" % _copy_err)
    sys.exit(1)

# 重置 admin 密码为 admin（隔离副本），便于拿真实 token 做反向对照
_salt = b"test-salt-16-bytes!"
_dk = hashlib.pbkdf2_hmac("sha256", b"admin", _salt, 210000)
_pw = "pbkdf2$210000$" + base64.b64encode(_salt).decode() + "$" + base64.b64encode(_dk).decode()
conn = sqlite3.connect(TMP_DB)
conn.execute("UPDATE users SET password=? WHERE username='admin'", (_pw,))
# 2026-12-02 P1：找一个「操作员」账号并把密码也设为已知值，用于构造
# 「合法签名 + 伪造 role=管理员」的提权 token —— 这才是真正验证 role 以 DB 为准
# 所需的账号（DB 里是操作员，token 声明管理员）。若副本无操作员账号则新建一只。
_op_row = conn.execute("SELECT id, username, password FROM users WHERE role='操作员' LIMIT 1").fetchone()
if _op_row is None:
    _op_id, _op_name = 9001, "test_operator_tmp"
    conn.execute("INSERT INTO users(id,username,password,role) VALUES(?,?,?,'操作员')",
                 (_op_id, _op_name, _pw))
else:
    _op_id, _op_name = _op_row[0], _op_row[1]
    conn.execute("UPDATE users SET password=? WHERE id=?", (_pw, _op_id))
conn.commit()
conn.close()

TMP_CONFIG = os.path.join(TEST_DIR, "config.json")
with open(TMP_CONFIG, "w", encoding="utf-8") as f:
    json.dump({
        "database_path": TMP_DB.replace("\\", "\\\\"),
        "app_settings": {"theme": "default", "auto_backup": False, "backup_interval": 24},
        "logging": {"log_dir": os.path.join(TEST_DIR, "logs"), "log_level": "INFO",
                    "max_log_size": 10485760, "backup_count": 5, "enable_console": False},
        "operation_logging": {"batch_size": 10, "max_batch_age": 60, "async_processing": False},
    }, f, ensure_ascii=False, indent=2)

os.environ["LEASE_CONFIG_PATH"] = TMP_CONFIG

from fastapi.testclient import TestClient  # noqa: E402
import main as app_module  # noqa: E402
import auth as auth_module  # noqa: E402
import jwt as pyjwt  # noqa: E402
from db_utils import DatabaseUtils  # noqa: E402
DatabaseUtils._money_migrated = None

client = TestClient(app_module.app)
FAILED, COUNT = [], [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print("  OK  " + name)
    else:
        print("  FAIL " + name + " " + extra)
        FAILED.append(name)


def _b64(obj):
    return base64.urlsafe_b64encode(
        json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()


# ---- 附件探针目录（真实 contract_files 下，atexit 清理）----
PROBE_DIR = os.path.join(PROJECT, "Data", "contract_files", "__test_probe__")
os.makedirs(PROBE_DIR, exist_ok=True)
PROBE_REL = "Data/contract_files/__test_probe__/__probe__.txt"
with open(os.path.join(PROBE_DIR, "__probe__.txt"), "w", encoding="utf-8") as f:
    f.write("probe-ok")

print("=" * 64)
print("Task #21：lease JWT 攻击面 + 附件路径穿越 回归")
print("=" * 64)

# ============================================================ [A] JWT
print("\n[A] JWT 攻击面")
r = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
check("A0 反向对照：真实登录成功", r.status_code == 200, r.text[:120])
good = r.json().get("token", "")
GOOD_H = {"Authorization": "Bearer " + good}
r = client.get("/api/system/info", headers=GOOD_H)
check("A0b 反向对照：真实 token 可用", r.status_code == 200, f"status={r.status_code}")

_payload = {"sub": "1", "username": "admin", "role": "管理员",
            "pwd": auth_module._password_signature(_pw),
            "exp": 9999999999, "iat": 1600000000}

cases = [
    # (名称, Authorization 头)
    ("签名被篡改（末位替换）",
     "Bearer " + good[:-1] + ("A" if good[-1] != "A" else "B")),
    ("已过期（exp 在过去，密钥正确）",
     "Bearer " + pyjwt.encode(dict(_payload, exp=1000000000), auth_module.SECRET_KEY, algorithm="HS256")),
    ("alg=none（完全无签名）",
     "Bearer " + _b64({"alg": "none", "typ": "JWT"}) + "." + _b64(_payload) + "."),
    ("alg=none + 假签名尾巴",
     "Bearer " + _b64({"alg": "none", "typ": "JWT"}) + "." + _b64(_payload) + ".ZmFrZQ"),
    ("alg 换成 HS512（算法混淆）",
     "Bearer " + pyjwt.encode(_payload, auth_module.SECRET_KEY, algorithm="HS512")),
    ("用错误密钥签名（HS256）",
     "Bearer " + pyjwt.encode(_payload, "attacker-controlled-secret", algorithm="HS256")),
    ("密码签名位不符（改密后旧 token）",
     "Bearer " + pyjwt.encode(dict(_payload, pwd="deadbeefdeadbeef"),
                              auth_module.SECRET_KEY, algorithm="HS256")),
    ("sub 指向不存在的账号",
     "Bearer " + pyjwt.encode(dict(_payload, sub="999999"),
                              auth_module.SECRET_KEY, algorithm="HS256")),
    ("sub 不是数字",
     "Bearer " + pyjwt.encode(dict(_payload, sub="admin"),
                              auth_module.SECRET_KEY, algorithm="HS256")),
    # 2026-12-02 P1：删除原「role 提权 pwd='x'」case —— 它因 pwd 签名不符被 401，
    # 与上一行「密码签名位不符」重复，从未真正验证 role 来源（假绿）。
    # 真正的提权验证移到下方独立断言块（合法签名 + 伪造 role）。
    ("空 token", "Bearer "),
    ("乱码 token", "Bearer not.a.jwt"),
    ("无 Bearer 前缀", good),
]
for name, hdr in cases:
    r = client.get("/api/system/info", headers={"Authorization": hdr})
    check("A:: %s -> 401" % name, r.status_code == 401, f"status={r.status_code} body={r.text[:80]}")

# 2026-12-02 P1 提权假绿修复：真正的「role 以 DB 为准」双向对照。
# 旧用例把 pwd 改成 'x' → 被密码校验先拒绝（401）而"通过"，从未验证 role 来源。
# 现在两条都用【合法 pwd 签名 + 正确密钥】，唯一变量是 token 里的 role 声明：
#   ① DB 里是【操作员】的账号，token 声明 role=管理员 → 必须 403（提权被拒）
#   ② DB 里是【管理员】的 admin，token 声明 role=操作员 → 必须 200（降级声明不影响 DB 管理员）
# 二者共同证明：权限取自 DB，token 内 role 声明不可信。
_op_payload = {"sub": str(_op_id), "username": _op_name, "role": "管理员",
               "pwd": auth_module._password_signature(_pw),
               "exp": 9999999999, "iat": 1600000000}
r_up = client.get("/api/settings/users",
                  headers={"Authorization": "Bearer " + pyjwt.encode(
                      _op_payload, auth_module.SECRET_KEY, algorithm="HS256")})
check("A:: 操作员账号伪造管理员 role -> 403（role 以 DB 为准，提权被拒）",
      r_up.status_code == 403, f"status={r_up.status_code}")

# 用真实登录 token 解出的 payload 改 role，确保 sub/pwd 都是副本库里的真值
# （不能硬编码 sub='1' —— 真实库 admin 的 id 未必是 1）。
_real_payload = pyjwt.decode(good, auth_module.SECRET_KEY, algorithms=["HS256"])
r_down = client.get("/api/settings/users",
                    headers={"Authorization": "Bearer " + pyjwt.encode(
                        dict(_real_payload, role="操作员"),
                        auth_module.SECRET_KEY, algorithm="HS256")})
check("A:: 管理员账号声明操作员 role -> 200（token role 被忽略，仍以 DB 管理员为准）",
      r_down.status_code == 200, f"status={r_down.status_code}")

# ============================================================ [B] 附件路径穿越
print("\n[B] 合同附件路径穿越")
r = client.get("/api/contracts/attachment/file",
               params={"path": PROBE_REL}, headers=GOOD_H)
check("B0 反向对照：目录内合法文件可下载", r.status_code == 200 and b"probe-ok" in r.content,
      f"status={r.status_code}")

bad_paths = [
    "../../.gitignore",
    "../../../README.md",
    "Data/contract_files/../../../requirements.txt",
    "Data/contract_files\\..\\..\\.gitignore",           # 反斜杠
    "..\\..\\config.json",
    os.path.abspath(os.path.join(PROJECT, "config.json")),  # 绝对路径
    "Data/contract_files/%2e%2e/%2e%2e/config.json",     # URL 编码的点
    "..%2F..%2Fconfig.json",
    "Data/contract_files",                                # 目录本身
    "Data/contract_files/__test_probe__/",                # 目录 + 尾斜杠
    "",                                                   # 空值
    ".",                                                  # 当前目录
]
for p in bad_paths:
    r = client.get("/api/contracts/attachment/file", params={"path": p}, headers=GOOD_H)
    check("B:: 穿越 %r -> 4xx（不回内容）" % p[:44],
          400 <= r.status_code < 500 and b"probe-ok" not in r.content,
          f"status={r.status_code}")

# 未登录也不得下载
r = client.get("/api/contracts/attachment/file", params={"path": PROBE_REL})
check("B:: 未登录下载附件 -> 401", r.status_code == 401, f"status={r.status_code}")

# ---- 上传文件名清洗（纯函数单测，不落盘）----
print("\n[B2] 上传文件名清洗 _safe_attach_name")
san = app_module._safe_attach_name
for raw, want in [
    ("../../etc/passwd", "passwd"),
    ("..\\..\\win.ini", "win.ini"),
    ("a/b/c.pdf", "c.pdf"),
    ('bad<>:"|?*.pdf', "bad_______.pdf"),   # < > : " | ? * 共 7 个非法字符
    ("  .hidden.pdf ", "hidden.pdf"),
    ("", "未命名文件"),
]:
    got = san(raw)
    check("B2:: %r -> %r" % (raw, want), got == want, f"got={got!r}")

print("\n" + "=" * 64)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败: {', '.join(FAILED)}")
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 🎉")
sys.exit(0)
