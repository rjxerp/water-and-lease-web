# -*- coding: utf-8 -*-
"""安全响应头 + 会话角色同步回归测试（2026-11-20）

覆盖两件事：

[A] 安全响应头（water / lease 两侧口径一致）
  · Permissions-Policy 必须下发（禁用地理位置/摄像头等高权限 API，零风险）
  · CSP 默认走 **Report-Only**（不阻断页面）——
    当前模板仍有 15 处内联 <script> + 119 处 on* 事件属性，
    直接 enforce 会让页面当场失效；先用 report 摸清改造点。
  · CSP_MODE=enforce 时改用强制头；CSP_MODE=off 时不下发。
  · 原有安全头不能被改丢（nosniff / SAMEORIGIN / Referrer-Policy）。

[B] water 会话角色同步
  · 角色被**降级** → 管理员接口立即 403（权限收缩），普通接口仍 200（不中断），
    且 session 里的 role 自动同步为库中最新角色
  · 账号被**禁用** / **删除** → 仍然 401 拒绝（不能因为改了角色逻辑就放宽）
  · 与 lease 侧口径一致：lease 的 get_current_user 返回库中当前 role，
    角色变更自动生效、用户无需重登。

数据一律走**副本**，绝不写线上库。
"""
import os
import sqlite3
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))          # water/tests
PROJECT = os.path.dirname(os.path.dirname(BASE))             # web程序合并版/
WATER_DIR = os.path.join(PROJECT, "water")
sys.path.insert(0, WATER_DIR)

import shutil  # noqa: E402

FAILED = []
COUNT = [0]


def check(name, cond, extra=""):
    COUNT[0] += 1
    if cond:
        print(f"  ✓ {name}")
    else:
        FAILED.append(name)
        print(f"  ✗ {name} {extra}")


# ================================================================
# [A] 安全响应头
# ================================================================
print("=" * 68)
print("安全响应头回归（water）")
print("=" * 68)

import app as wapp  # noqa: E402

client = wapp.app.test_client()
resp = client.get("/login")
headers = resp.headers

check("Permissions-Policy 已下发",
      bool(headers.get("Permissions-Policy")),
      headers.get("Permissions-Policy", "(无)"))
_pp = headers.get("Permissions-Policy") or ""
check("Permissions-Policy 禁用了高权限 API",
      all(d in _pp for d in ("geolocation=()", "camera=()", "microphone=()")),
      _pp)

# CSP 默认 report-only
check("CSP 默认走 Report-Only（不阻断页面）",
      bool(headers.get("Content-Security-Policy-Report-Only")),
      "Report-Only=%r Enforce=%r" % (headers.get("Content-Security-Policy-Report-Only"),
                                     headers.get("Content-Security-Policy")))
_csp_ro = headers.get("Content-Security-Policy-Report-Only") or ""
check("CSP 含 object-src 'none'（禁插件）", "object-src 'none'" in _csp_ro, _csp_ro)
check("CSP 含 base-uri 'self'（禁 base 改写）", "base-uri 'self'" in _csp_ro, _csp_ro)
check("CSP 含 frame-ancestors 'self'", "frame-ancestors 'self'" in _csp_ro, _csp_ro)
check("CSP 不含 unsafe-inline 的 script-src（便于定位内联脚本）",
      "script-src 'self'" in _csp_ro and "script-src 'self' 'unsafe-inline'" not in _csp_ro,
      _csp_ro)

# 原有安全头没被改丢
check("X-Content-Type-Options 仍为 nosniff",
      headers.get("X-Content-Type-Options") == "nosniff")
check("X-Frame-Options 仍为 SAMEORIGIN",
      headers.get("X-Frame-Options") == "SAMEORIGIN")
check("Referrer-Policy 仍下发", bool(headers.get("Referrer-Policy")))

# CSP_MODE 三种模式的行为
_orig_mode = wapp.CSP_MODE
try:
    wapp.CSP_MODE = "enforce"
    r2 = wapp.app.test_client().get("/login")
    check("CSP_MODE=enforce 时下发强制头",
          bool(r2.headers.get("Content-Security-Policy"))
          and not r2.headers.get("Content-Security-Policy-Report-Only"),
          "Enforce=%r" % r2.headers.get("Content-Security-Policy"))

    wapp.CSP_MODE = "off"
    r3 = wapp.app.test_client().get("/login")
    check("CSP_MODE=off 时不下发 CSP",
          not r3.headers.get("Content-Security-Policy")
          and not r3.headers.get("Content-Security-Policy-Report-Only"))
    check("CSP_MODE=off 时 Permissions-Policy 仍下发（独立开关）",
          bool(r3.headers.get("Permissions-Policy")))
finally:
    wapp.CSP_MODE = _orig_mode


# ================================================================
# [A2] CSP 策略与现有前端的兼容性（防止将来引入外域资源时无声破坏）
# ================================================================
print()
print("=" * 68)
print("CSP 策略与前端资源兼容性")
print("=" * 68)

import re  # noqa: E402

_ext_hosts = set()
_frame_tags = 0
_scanned = 0
for _base in ("water/templates", "water/static", "lease/static"):
    _root = os.path.join(PROJECT, _base)
    if not os.path.isdir(_root):
        continue
    for _b, _ds, _fs in os.walk(_root):
        for _fn in _fs:
            if not _fn.endswith((".html", ".js", ".css")):
                continue
            _scanned += 1
            try:
                _s = open(os.path.join(_b, _fn), encoding="utf-8", errors="ignore").read()
            except OSError:
                continue
            for _u in re.findall(r'(?:src|href)\s*=\s*["\'](https?://[^"\']+)', _s):
                _ext_hosts.add(_u.split("/")[2])
            for _u in re.findall(r'@import\s+["\'](https?://[^"\']+)', _s):
                _ext_hosts.add(_u.split("/")[2])
            for _u in re.findall(r'url\(\s*["\']?(https?://[^)\"\']+)', _s):
                _ext_hosts.add(_u.split("/")[2])
            _frame_tags += len(re.findall(r"<iframe|<embed|<object", _s))

check("前端无外域资源引用（CSP default-src 'self' 不会阻断）",
      not _ext_hosts, "外域: %s" % sorted(_ext_hosts))
check("前端无 iframe/embed/object（object-src 'none' 兼容）",
      _frame_tags == 0, "共 %d 处" % _frame_tags)
check("确实扫描到了前端文件（防止扫描路径写错导致恒真）",
      _scanned > 10, "仅扫描到 %d 个文件" % _scanned)


# ================================================================
# [A3] lease 侧安全响应头（口径必须与 water 一致）
# ================================================================
print()
print("=" * 68)
print("lease 侧安全响应头")
print("=" * 68)

_LEASE_BACKEND = os.path.join(PROJECT, "lease", "backend")
if os.path.isdir(_LEASE_BACKEND):
    sys.path.insert(0, _LEASE_BACKEND)
    os.environ.setdefault("LEASE_CONFIG_PATH",
                          os.path.join(PROJECT, "lease", "config.json"))
    try:
        import main as lease_main  # noqa: E402
        from fastapi.testclient import TestClient  # noqa: E402

        _lc = TestClient(lease_main.app)
        _lr = _lc.get("/")
        _lh = _lr.headers
        check("lease 下发 Permissions-Policy",
              bool(_lh.get("Permissions-Policy")),
              _lh.get("Permissions-Policy", "(无)"))
        check("lease 下发 CSP Report-Only",
              bool(_lh.get("Content-Security-Policy-Report-Only")),
              "RO=%r Enforce=%r" % (_lh.get("Content-Security-Policy-Report-Only"),
                                    _lh.get("Content-Security-Policy")))
        check("lease 的 X-Content-Type-Options 为 nosniff",
              _lh.get("X-Content-Type-Options") == "nosniff")
        check("lease 的 X-Frame-Options 为 SAMEORIGIN",
              _lh.get("X-Frame-Options") == "SAMEORIGIN")
        check("lease 的 Referrer-Policy 已下发",
              bool(_lh.get("Referrer-Policy")))
        check("lease 首页正常返回 200", _lr.status_code == 200,
              "实际 %s" % _lr.status_code)
    except Exception as _e:
        check("lease 侧安全头可加载", False, "%s: %s" % (type(_e).__name__, _e))
else:
    check("lease/backend 目录存在", False, _LEASE_BACKEND)


# ================================================================
# [B] water 会话角色同步
# ================================================================
print()
print("=" * 68)
print("water 会话角色同步回归")
print("=" * 68)

from core import web_data as wd  # noqa: E402

LIVE = os.path.join(PROJECT, "water", "data", "water_electricity.db")
_tmpdir = tempfile.mkdtemp(prefix="water_sec_")
_copy = os.path.join(_tmpdir, "copy.db")
try:
    _s = sqlite3.connect(LIVE)
    _d = sqlite3.connect(_copy)
    _s.backup(_d)
    _s.close()
    _d.close()

    _orig_db = wd.DB_PATH
    wd.DB_PATH = _copy
    try:
        def _make_client(role="管理员", uid=1):
            c = wapp.app.test_client()
            with c.session_transaction() as s:
                s["user"] = {"id": uid, "username": "admin", "role": role}
            return c

        def _set_user(**fields):
            conn = sqlite3.connect(_copy)
            sets = ", ".join("%s=?" % k for k in fields)
            conn.execute("UPDATE users SET %s WHERE id=?" % sets,
                         tuple(fields.values()) + (1,))
            conn.commit()
            conn.close()

        # ① 降级：管理员 → 抄表员
        c = _make_client()
        check("降级前 /api/users 为 200（管理员可用）",
              c.get("/api/users").status_code == 200)
        _set_user(role="抄表员")
        r_users = c.get("/api/users")
        r_tenants = c.get("/api/tenants")
        check("降级后 /api/users 为 403（管理员权限立即收缩）",
              r_users.status_code == 403, "实际 %s" % r_users.status_code)
        check("降级后 /api/tenants 仍为 200（普通业务不中断）",
              r_tenants.status_code == 200, "实际 %s" % r_tenants.status_code)
        with c.session_transaction() as s:
            _role = (s.get("user") or {}).get("role")
        check("会话里的角色已自动同步为最新角色", _role == "抄表员", "实际 %r" % _role)

        # ② 禁用：仍必须 401
        c2 = _make_client()
        _set_user(status="禁用")
        check("账号被禁用后仍被拒绝（401）",
              c2.get("/api/users").status_code == 401,
              "实际 %s" % c2.get("/api/users").status_code)

        # ③ 删除：仍必须 401
        conn = sqlite3.connect(_copy)
        conn.execute("DELETE FROM users WHERE id=1")
        conn.commit()
        conn.close()
        c3 = _make_client()
        check("账号被删除后仍被拒绝（401）",
              c3.get("/api/users").status_code == 401,
              "实际 %s" % c3.get("/api/users").status_code)
    finally:
        wd.DB_PATH = _orig_db
finally:
    shutil.rmtree(_tmpdir, ignore_errors=True)

# 线上库必须没被动过
try:
    _c = sqlite3.connect("file:%s?mode=ro" % LIVE.replace("\\", "/"), uri=True)
    _n = list(_c.execute("select count(*) from users"))[0][0]
    _c.close()
    check("线上库 users 表未被改动（2 个账号）", _n == 2, "实际 %d" % _n)
except Exception as _e:
    check("线上库 users 表未被改动", False, str(_e))

# ------------------------------------------------------------ 汇总
print()
print("-" * 68)
print(f"结果: {COUNT[0] - len(FAILED)}/{COUNT[0]} 通过")
if FAILED:
    print("失败项:")
    for f in FAILED:
        print("  -", f)
    sys.exit(1)
print("全部通过 🎉")
