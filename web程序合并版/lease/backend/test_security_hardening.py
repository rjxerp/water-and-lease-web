# -*- coding: utf-8 -*-
"""安全加固回归测试（2026-09-17 交付整改配套）

锁定本轮交付整改的安全行为，防止回退：
  R-02  CORS 收敛为同源白名单（恶意 Origin 拿不到放行头）
  R-03  /docs /redoc /openapi.json 全部 404
  R-07  安全响应头（nosniff / X-Frame-Options / Referrer-Policy）
  R-09  /api/system/info 的数据库绝对路径仅管理员可见
  F-04  切换/恢复数据库接口的路径软校验（非 .db / 不存在的文件被拒）
  权限矩阵  未登录 401；操作员访问管理接口 403

隔离方案：与 test_web_api.py 相同 —— 复制 Data/Test_Contract_SQLite.db 副本 +
隔离 config.json，正式库全程只读。
"""
import os
import sys
import json
import shutil
import sqlite3

BASE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(BASE)
sys.path.insert(0, BASE)
from test_support import make_test_copy, purge_test_dir, resolve_source_db  # noqa: E402

# 2026-11-20：临时目录改用系统临时目录（tempfile.mkdtemp），不再用仓库内的
# _sec_test/。
#   原因：仓库内目录会被安全删除中间件接管（转回收站），文件被占用时删除失败
#   且被 ignore_errors 静默吞掉 → 目录里残留上一轮的 config.json / sec.db：
#     - 残留 config.json 会让本轮读到**指向别的库**的配置；
#     - 残留 sec.db 让「创建操作员 secop」撞 UNIQUE 约束。
#   mkdtemp 每次都是全新目录，天然无残留；退出时随系统临时目录一起回收。
import tempfile  # noqa: E402
TEST_DIR = tempfile.mkdtemp(prefix="sec_test_")
import atexit


def _cleanup_test_dir():
    try:  # 先释放连接池里的连接，否则 Windows 下打开的 .db 文件删不掉
        import db_utils as _du
        for _c in list(getattr(_du.DatabaseUtils, "_connection_pool", [])):
            try:
                _du.DatabaseUtils.close_connection(_c)
            except Exception:
                # 测试脚本：清理失败不影响断言结果，无需处理。
                pass
    except Exception:
        # 测试脚本：清理失败不影响断言结果，无需处理。
        pass
    purge_test_dir(TEST_DIR)


atexit.register(_cleanup_test_dir)
os.makedirs(TEST_DIR, exist_ok=True)

SRC_DB = os.path.join(PROJECT, "Data", "Test_Contract_SQLite.db")
TMP_DB = os.path.join(TEST_DIR, "sec.db")
# 2026-09-18 加固：先校验可用源库再复制，避免 0 字节/损坏源被 sqlite3 静默当空库
sys.path.insert(0, BASE)

_src_path = resolve_source_db()
if not _src_path:
    print("  [SKIP] 找不到可用数据库源（Data/ 与 backup/ 均不可用），本套件跳过")
    sys.exit(0)
# 2026-11-20 修复：改用 test_support.make_test_copy（backup API 复制 + 先清残留），
# 与 test_web_api.py 保持一致。
# shutil.copy2 只搬主文件、丢掉 -wal 里的数据，且与残留旧 -wal 组合会 salt 不匹配
# → SQLite 判库 malformed → 备份时 integrity_check 失败 → 用例成片失败。
# 2026-11-20：临时目录已改为 tempfile.mkdtemp（见文件上方）——
# 每次都是**全新空目录**，天然没有上一轮残留，不需要再 purge。
# （原先用仓库内 _sec_test/，残留的旧副本带着测试造的数据，且本环境下删除 .db
#   会被安全删除中间件接管并失败 → 旧副本删不掉/被沿用 → 计数类断言时红时绿。）
os.makedirs(TEST_DIR, exist_ok=True)
_copy_err = make_test_copy(_src_path, TMP_DB)
if _copy_err:
    print("  [ERROR] %s" % _copy_err)
    sys.exit(1)

# 重置 admin 密码为 admin（隔离副本）
import hashlib, base64  # noqa: E402
_salt = b"test-salt-16-bytes!"
_dk = hashlib.pbkdf2_hmac("sha256", b"admin", _salt, 210000)
_pw = "pbkdf2$210000$" + base64.b64encode(_salt).decode() + "$" + base64.b64encode(_dk).decode()
conn = sqlite3.connect(TMP_DB)
conn.execute("UPDATE users SET password=? WHERE username='admin'", (_pw,))
conn.commit()
conn.close()

TMP_CONFIG = os.path.join(TEST_DIR, "config.json")
cfg = {
    "database_path": TMP_DB.replace("\\", "\\\\"),
    "app_settings": {"theme": "default", "auto_backup": False, "backup_interval": 24},
    "logging": {"log_dir": os.path.join(TEST_DIR, "logs"), "log_level": "INFO",
                "max_log_size": 10485760, "backup_count": 5, "enable_console": False},
    "operation_logging": {"batch_size": 10, "max_batch_age": 60, "async_processing": False},
}
with open(TMP_CONFIG, "w", encoding="utf-8") as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)

os.environ["LEASE_CONFIG_PATH"] = TMP_CONFIG

from fastapi.testclient import TestClient  # noqa: E402
import main as app_module  # noqa: E402
from db_utils import DatabaseUtils  # noqa: E402
DatabaseUtils._money_migrated = None

client = TestClient(app_module.app)

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  OK  {name}")
    else:
        print(f"  FAIL {name} {extra}")
        FAILED.append(name)


print("=" * 64)
print("安全加固回归（数据源隔离到副本库）")
print("=" * 64)

# ---- 登录 ----
r = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
check("[1] admin 登录", r.status_code == 200, r.text[:120])
admin_h = {"Authorization": "Bearer " + r.json().get("token", "")}

# ---- R-03：API 文档端点关闭 ----
for ep in ("/docs", "/redoc", "/openapi.json"):
    r = client.get(ep)
    check(f"[2] {ep} 已关闭（404）", r.status_code == 404, f"status={r.status_code}")

# ---- R-07：安全响应头 ----
r = client.get("/api/health")
check("[3] X-Content-Type-Options: nosniff", r.headers.get("x-content-type-options") == "nosniff")
check("[4] X-Frame-Options: SAMEORIGIN", r.headers.get("x-frame-options") == "SAMEORIGIN")
check("[5] Referrer-Policy: same-origin", r.headers.get("referrer-policy") == "same-origin")

# ---- R-02：CORS 同源白名单 ----
r = client.options("/api/contracts", headers={
    "Origin": "http://127.0.0.1:8000",
    "Access-Control-Request-Method": "GET",
})
check("[6] 同源 Origin 预检放行", r.status_code in (200, 204)
      and r.headers.get("access-control-allow-origin") == "http://127.0.0.1:8000",
      f"status={r.status_code} allow-origin={r.headers.get('access-control-allow-origin')}")
r = client.options("/api/contracts", headers={
    "Origin": "http://evil.example.com",
    "Access-Control-Request-Method": "GET",
})
check("[7] 恶意 Origin 不放行", r.headers.get("access-control-allow-origin") != "http://evil.example.com",
      f"allow-origin={r.headers.get('access-control-allow-origin')}")

# ---- 权限矩阵：未登录 401 ----
for ep, method in [("/api/contracts", "get"), ("/api/rents", "get"),
                   ("/api/settings/users", "get"), ("/api/settings/backup", "post"),
                   ("/api/settings/restore", "post"), ("/api/settings/initialize", "post"),
                   ("/api/settings/switch-database", "post"), ("/api/settings/create-database", "post")]:
    if method == "post":
        r = client.post(ep, json={})
    else:
        r = client.get(ep)
    check(f"[8] 未登录 {method.upper()} {ep} -> 401", r.status_code == 401, f"status={r.status_code}")

# ---- 操作员：普通接口可用、管理接口 403、拿不到绝对路径（R-09）----
r = client.post("/api/settings/users", json={"username": "secop", "password": "op123456", "role": "操作员"},
                headers=admin_h)
check("[9] 创建操作员", r.status_code == 200, r.text[:120])
r = client.post("/api/auth/login", json={"username": "secop", "password": "op123456"})
check("[10] 操作员登录", r.status_code == 200, r.text[:120])
op_h = {"Authorization": "Bearer " + r.json().get("token", "")}

r = client.get("/api/system/info", headers=op_h)
check("[11] 操作员 system/info 不含 database_path", r.status_code == 200 and "database_path" not in r.json(),
      f"keys={list(r.json().keys())}")
r = client.get("/api/system/info", headers=admin_h)
check("[12] 管理员 system/info 含 database_path", "database_path" in r.json())
r = client.get("/api/settings/users", headers=op_h)
check("[13] 操作员访问用户管理 -> 403", r.status_code == 403)
r = client.post("/api/settings/restore", json={"backup_path": "x.db"}, headers=op_h)
check("[14] 操作员恢复数据 -> 403", r.status_code == 403)

# ---- F-04：路径软校验 ----
r = client.post("/api/settings/switch-database", json={"db_path": r"C:\Windows\notepad.exe"}, headers=admin_h)
check("[15] 切库拒绝非 .db 文件", r.status_code == 400 and ".db" in r.json().get("detail", ""), r.text[:120])
r = client.post("/api/settings/switch-database", json={"db_path": os.path.join(TEST_DIR, "nope.db")},
                headers=admin_h)
check("[16] 切库拒绝不存在的文件", r.status_code == 400, r.text[:120])
r = client.post("/api/settings/restore", json={"backup_path": "config.json"}, headers=admin_h)
check("[17] 恢复拒绝非 .db 文件", r.status_code == 400 and ".db" in r.json().get("detail", ""), r.text[:120])
r = client.post("/api/settings/create-database", json={"db_path": r"C:\Windows\System32\evil.db"},
                headers=admin_h)
check("[18] 建库拒绝目标目录不存在", r.status_code == 400, r.text[:120])
# 合法路径仍可用（切回测试库本身，不影响后续）
r = client.post("/api/settings/switch-database", json={"db_path": TMP_DB}, headers=admin_h)
check("[19] 切换到合法 .db 仍可用", r.status_code == 200, r.text[:120])

# ---- P-03：异常详情不回传（人为制造异常难以稳定触发，此处仅验证通用文案接口存在性）----
r = client.get("/api/dashboard/stats", headers=admin_h)
check("[20] 仪表盘统计正常", r.status_code == 200, r.text[:120])

# ---- 汇总 ----
print("\n" + "=" * 64)
if FAILED:
    print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过；失败: {', '.join(FAILED)}")
    sys.exit(1)
print(f"结果: {COUNT[0]}/{COUNT[0]} 全部通过 🎉")
sys.exit(0)
