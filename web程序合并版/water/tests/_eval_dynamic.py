# -*- coding: utf-8 -*-
"""water 子系统动态测试：主要场景 + 边界 + 越权/注入/CSRF 尝试。

数据隔离：把线上库备份成副本，把 wd.DB_PATH 指向副本后测试，绝不写线上库。
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WATER = os.path.join(BASE, "water")
sys.path.insert(0, WATER)
os.chdir(WATER)

import app as water_app  # noqa: E402
from core import web_data as wd  # noqa: E402

LIVE = wd.DB_PATH
COPY = os.path.join(tempfile.gettempdir(), "water_eval_copy.db")
if os.path.exists(COPY):
    os.remove(COPY)
sqlite3.connect(LIVE).backup(sqlite3.connect(COPY))
wd.DB_PATH = COPY

flask_app = water_app.app
R = []          # 结果收集


def rec(cat, name, detail):
    R.append((cat, name, detail))
    print("[%-6s] %-38s %s" % (cat, name, detail))


def main():
    live_tenants = sqlite3.connect("file:%s?mode=ro" % LIVE, uri=True).execute(
        "SELECT COUNT(*) FROM tenants").fetchone()[0]

    with flask_app.test_client() as c:
        # ============ A. 会话与登录 ============
        r = c.post("/login", data={"username": "admin", "password": "wrong-pass-xyz"},
                   follow_redirects=False)
        rec("A-认证", "错误密码登录", "HTTP %s（应拒绝）" % r.status_code)

        # 逐次失败，观察锁定
        codes = []
        for i in range(6):
            rr = c.post("/login", data={"username": "admin", "password": "bad%d" % i},
                        follow_redirects=False)
            codes.append(rr.status_code)
        rec("A-认证", "连续 6 次错误密码", "状态码序列 %s" % codes)

        # 正确密码（若已锁定会失败）
        ok_user = None
        r = c.post("/login", data={"username": "admin", "password": "admin123"},
                   follow_redirects=False)
        if r.status_code in (301, 302):
            ok_user = True
        rec("A-认证", "锁定后正确密码", "HTTP %s → %s" % (
            r.status_code, "仍可登录（锁定被绕过）" if ok_user else "被锁定拦截（符合预期）"))

        # 换一个 client，用真实口令登录成功（口令从用户表拿不到，改用直接置 session）
        with flask_app.test_client() as c2:
            with c2.session_transaction() as s:
                s["user"] = {"username": "admin", "role": "admin", "name": "admin"}
            r = c2.get("/api/dashboard")
            rec("A-认证", "伪造 session 直取受保护接口",
                "HTTP %s（%s）" % (r.status_code, "可访问" if r.status_code == 200 else "被拦"))

            # Cookie 标志
            with flask_app.test_client() as c3:
                rr = c3.post("/login", data={"username": "admin", "password": "x"})
                sc = rr.headers.get("Set-Cookie", "")
                flags = [k for k in ("HttpOnly", "Secure", "SameSite") if k.lower() in sc.lower()]
                rec("A-认证", "会话 Cookie 标志",
                    "命中 %s；缺失 %s" % (flags or "无",
                                        [k for k in ("HttpOnly", "Secure", "SameSite") if k not in flags]))

        # ============ B. 越权 ============
        roles = sqlite3.connect("file:%s?mode=ro" % COPY, uri=True).execute(
            "SELECT username, role FROM users").fetchall()
        rec("B-越权", "用户表角色分布", str(roles))
        non_admin = [u for u, ro in roles if ro != "admin"]
        if non_admin:
            with flask_app.test_client() as c4:
                with c4.session_transaction() as s:
                    s["user"] = {"username": non_admin[0], "role": "user", "name": non_admin[0]}
                for p in ("/api/users", "/api/backups", "/api/settings", "/users", "/settings"):
                    rr = c4.get(p)
                    rec("B-越权", "普通用户访问 %s" % p, "HTTP %s" % rr.status_code)
        else:
            rec("B-越权", "普通用户越权测试", "跳过：库里没有非 admin 用户")

        # ============ C. 边界与异常输入 ============
        with flask_app.test_client() as c5:
            with c5.session_transaction() as s:
                s["user"] = {"username": "admin", "role": "admin", "name": "admin"}

            cases = [
                ("分页 size 超大", "/api/charges?page=1&size=999999"),
                ("分页 size 负数", "/api/charges?page=1&size=-1"),
                ("分页 size 非数字", "/api/charges?page=1&size=abc"),
                ("分页 page 负数", "/api/charges?page=-5&size=20"),
                ("分页 page 天文数字", "/api/charges?page=99999999999&size=20"),
                ("月份格式错", "/api/charges?month=2026-13"),
                ("月份为字符串", "/api/charges?month=abc"),
                ("月份为空", "/api/charges?month="),
                ("租户ID注入", "/api/charges?tenant_id=1%20OR%201=1"),
                ("关键字注入", "/api/charges?keyword=%27%20OR%201%3D1%20--"),
                ("关键字超长", "/api/charges?keyword=" + "A" * 5000),
                ("欠费页分页越界", "/api/arrears?page=99999&size=20"),
                ("抄表页", "/api/readings?page=1&size=50"),
                ("仪表盘", "/api/dashboard"),
                ("关于页", "/api/about"),
            ]
            t0 = time.time()
            for label, url in cases:
                try:
                    st = time.time()
                    rr = c5.get(url, follow_redirects=False)
                    dt = (time.time() - st) * 1000
                    body = rr.get_data()
                    extra = ""
                    if rr.status_code == 200 and body[:1] in (b"{", b"["):
                        try:
                            j = json.loads(body)
                            if isinstance(j, dict) and "data" in j:
                                extra = "返回 %s 条" % len(j.get("data") or [])
                        except Exception:
                            # 有意静默：响应体不是 JSON（例如 HTML 错误页）时，
                            # 保持 extra 为空即可 —— 这是评测脚本的预期分支，不是故障。
                            pass
                    rec("C-边界", label, "HTTP %s %s %.0fms" % (rr.status_code, extra, dt))
                except Exception as e:
                    rec("C-边界", label, "异常 %s: %s" % (type(e).__name__, e))
            rec("C-边界", "上述 15 项总耗时", "%.0fms" % ((time.time() - t0) * 1000))

        # ============ D. CSRF ============
        with flask_app.test_client() as c6:
            with c6.session_transaction() as s:
                s["user"] = {"username": "admin", "role": "admin", "name": "admin"}
            # 无任何 CSRF token 的写请求，且带外部 Origin
            rr = c6.post("/api/payments/batch",
                         data=json.dumps({"items": [], "payment_date": "2026-10-01"}),
                         content_type="application/json",
                         headers={"Origin": "http://evil.example.com",
                                  "Referer": "http://evil.example.com/x"})
            rec("D-CSRF", "跨站 Origin 的写请求", "HTTP %s → %s" % (
                rr.status_code, "未校验来源，CSRF 风险成立" if rr.status_code < 400 else "已拦截"))

        # ============ E. 业务边界 ============
        with flask_app.test_client() as c7:
            with c7.session_transaction() as s:
                s["user"] = {"username": "admin", "role": "admin", "name": "admin"}
            # 批量收费日期边界
            for d in ("2026-02-30", "2026-13-01", "", "2026/10/01", "2026-10-01", None):
                payload = {"items": [{"charge_id": 999999, "amount": 1}], "payment_date": d}
                if d is None:
                    payload.pop("payment_date")
                rr = c7.post("/api/payments/batch", data=json.dumps(payload),
                             content_type="application/json")
                try:
                    j = rr.get_json() or {}
                except Exception:
                    j = {}
                rec("E-业务", "批量收费日期=%r" % (d,),
                    "HTTP %s ok=%s msg=%s" % (rr.status_code, j.get("ok"), (j.get("msg") or "")[:46]))

            # 收款表导出
            t = time.time()
            rr = c7.post("/api/charges/receipt", data=json.dumps({"month": "2026-09"}),
                         content_type="application/json")
            rec("E-业务", "制作收款表 2026-09",
                "HTTP %s %.0fms %s" % (rr.status_code, (time.time() - t) * 1000,
                                       (rr.get_json() or {}).get("msg", "")[:60]))

            # 导出接口
            for label, url in [("费用表导出", "/api/charges/export?month=2026-09"),
                               ("欠费表导出", "/api/arrears/export"),
                               ("抄表表导出", "/api/readings/export")]:
                t = time.time()
                rr = c7.get(url)
                rec("E-业务", label, "HTTP %s %.0fms %d bytes" % (
                    rr.status_code, (time.time() - t) * 1000, len(rr.get_data())))

            # 导入：垃圾文件 / 空文件 / 超大行数
            for label, data in [("空文件导入", (io.BytesIO(b""), "x.xlsx")),
                                ("垃圾内容导入", (io.BytesIO(b"not an excel at all"), "x.xlsx"))]:
                t = time.time()
                rr = c7.post("/api/tenants/import", data={"file": data},
                             content_type="multipart/form-data")
                rec("E-业务", label, "HTTP %s %.0fms %s" % (
                    rr.status_code, (time.time() - t) * 1000,
                    (rr.get_json() or {}).get("msg", "")[:50] if rr.status_code == 200 else ""))

        # ============ F. 数据未被污染核对 ============
        after = sqlite3.connect("file:%s?mode=ro" % LIVE, uri=True).execute(
            "SELECT COUNT(*) FROM tenants").fetchone()[0]
        rec("F-隔离", "线上库租户数（测前/测后）", "%s / %s → %s" % (
            live_tenants, after, "未被改动" if live_tenants == after else "★被改动！"))

    print("\n" + "=" * 78)
    print("汇总：共 %d 项" % len(R))
    return 0


if __name__ == "__main__":
    sys.exit(main())
