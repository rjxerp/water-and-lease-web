# -*- coding: utf-8 -*-
"""运行期冒烟验证 —— 真实启动两个子系统并打真实接口（只读）。

本脚本沉淀自 2026-11-17 的代码库全面审查。审查期间有 3 处断言写错，
经逐条核实**全部是断言问题，不是产品缺陷**，修正要点：
  1) water 静态文件真实路径是 /static/style.css（Flask static 挂在根）
     —— v1 误写为 /static/css/style.css
  2) water 的 login_required 用**会话重定向**（302 → 登录页），
     不是 401 —— v1 只判了 401/403/500
  3) lease 登录真实路由是 POST /api/auth/login —— v1 误写为 /api/login

本版只读：只打 GET 与登录，不做任何写操作。
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

WATER = "http://127.0.0.1:8088"
LEASE = "http://127.0.0.1:8000"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随 302：否则 urllib 会自动跳到登录页，看到的是登录页的 200，
    会把「被拒绝」误判成「放行」。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER_NR = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         NoRedirect())

results = []


def rec(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("  [OK]   " if ok else "  [FAIL] ") + name + ("  " + detail if detail else ""))
    return ok


def port_alive(port):
    s = socket.socket()
    s.settimeout(1.5)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def http_req(url, timeout=8, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method=method)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def wait_port(port, seconds=45):
    t0 = time.time()
    while time.time() - t0 < seconds:
        if port_alive(port):
            return time.time() - t0
        time.sleep(0.7)
    return None


def main():
    print("=" * 66)
    print("运行期冒烟验证 —— 真实启动 + 打接口（只读）")
    print("=" * 66)

    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env.pop(k, None)

    water_proc = lease_proc = None
    try:
        print("\n1) 启动服务")
        water_proc = subprocess.Popen(
            [PY, "-c", "import sys;sys.path.insert(0,'water');import app;app.app.run(host='127.0.0.1',port=8088,debug=False,use_reloader=False)"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        lease_proc = subprocess.Popen(
            [PY, "-c", "import sys,os;sys.path.insert(0,'lease/backend');os.environ.setdefault('LEASE_CONFIG_PATH',os.path.abspath('lease/config.json'));sys.path.insert(0,'lease');import uvicorn;from backend.main import app;uvicorn.run(app,host='127.0.0.1',port=8000,log_level='warning')"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        tw = wait_port(8088)
        tl = wait_port(8000)
        rec("water 8088 端口就绪", tw is not None, (f"{tw:.1f}s" if tw else "超时"))
        rec("lease 8000 端口就绪", tl is not None, (f"{tl:.1f}s" if tl else "超时"))

        print("\n2) 接口冒烟")
        st, body, _ = http_req(WATER + "/login")
        rec("water GET /login 返回 200", st == 200, f"{st}, {len(body)} 字节")
        st, body, _ = http_req(LEASE + "/api/health")
        rec("lease GET /api/health 返回 200", st == 200, f"{st}")
        j = json.loads(body.decode("utf-8")) if st == 200 else {}
        rec("lease health 报库连接正常",
            j.get("database") == "ok" and j.get("db_tables_ok") is True,
            str(j.get("detail")))

        print("\n3) 静态资源（路径已按实际路由修正）")
        for url, label in ((WATER + "/static/style.css", "water /static/style.css"),
                           (WATER + "/static/app.js", "water /static/app.js"),
                           (LEASE + "/static/js/app.js", "lease /static/js/app.js")):
            st, body, _ = http_req(url)
            rec(label + " 可访问", st == 200 and len(body) > 0,
                f"{st}, {len(body)} 字节")

        print("\n4) 鉴权边界（water 用会话重定向 302，lease 用 401）")
        # 注意：water 的 /api/tenants GET 是**公开只读**接口（按设计，
        # 只有同名的 POST/PUT/DELETE 挂了 @login_required/@admin_required）。
        # 故鉴权边界改验「写操作未授权被拒」—— POST /api/tenants。
        # 用不跟随重定向的客户端：否则会自动跳到 /login，看到登录页的 200
        for meth, label in (("GET", "water GET /api/tenants"),
                            ("POST", "water POST /api/tenants")):
            req = urllib.request.Request(
                WATER + "/api/tenants",
                data=(b"{}" if meth == "POST" else None), method=meth,
                headers=({"Content-Type": "application/json"}
                         if meth == "POST" else {}))
            try:
                with OPENER_NR.open(req, timeout=8) as r:
                    st, loc = r.status, r.headers.get("Location", "")
            except urllib.error.HTTPError as e:
                st, loc = e.code, e.headers.get("Location", "")
            rec(label + " 未授权被拒（302 → 登录页）",
                st in (302, 401, 403) and "/login" in loc,
                f"status={st} Location={loc}")
        st, body, _ = http_req(LEASE + "/api/contracts")
        rec("lease 未授权访问受保护接口被拒（401）",
            st in (401, 403), f"status={st}")

        print("\n5) 真实数据流动（lease 登录 + 受保护查询）")
        payload = json.dumps({"username": "admin", "password": "admin"}).encode("utf-8")
        st, body, _ = http_req(LEASE + "/api/auth/login", data=payload,
                           headers={"Content-Type": "application/json"})
        rec("lease POST /api/auth/login 可达（非 500）", st < 500, f"status={st}")
        if st == 200:
            j = json.loads(body.decode("utf-8"))
            d = j.get("data") or {}
            tok = d.get("token") or j.get("token")
            rec("登录返回 token", bool(tok), (str(tok)[:16] + "..." if tok else "无"))
            if tok:
                st2, b2, _ = http_req(LEASE + "/api/contracts",
                                  headers={"Authorization": "Bearer " + tok})
                rec("带 token 查询合同列表返回 200", st2 == 200, f"status={st2}")
                if st2 == 200:
                    jj = json.loads(b2.decode("utf-8"))
                    data = jj.get("data")
                    n = len(data) if isinstance(data, list) else -1
                    rec("合同列表含真实数据", n > 0, f"{n} 条")
                # 报表接口：验证本次改的相对路径在真实运行期正确解析
                # 参数名是 report_type/start_date/end_date（不是 type）
                q = ("/api/reports?report_type=%E5%90%88%E5%90%8C%E7%BB%9F%E8%AE%A1%E6%8A%A5%E8%A1%A8"
                     "&start_date=2020-01-01&end_date=2030-12-31")
                st3, b3, _ = http_req(LEASE + q,
                                      headers={"Authorization": "Bearer " + tok})
                rec("带 token 查询报表返回 200", st3 == 200, f"status={st3}")
                if st3 == 200:
                    jj = json.loads(b3.decode("utf-8"))
                    hdrs = jj.get("headers") or []
                    rows = jj.get("rows") or []
                    rec("报表返回表头与数据行", bool(hdrs), f"{len(hdrs)} 列, {len(rows)} 行")
        else:
            print("     （登录未返回 200，跳过后续鉴权查询；"
                  "账号密码以库内为准，不猜测）")

        print("\n6) water 登录（会话制）")
        # water 用 Flask 会话；用 /api/login 拿会话 Cookie 再查受保护接口
        import http.cookiejar
        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(cj))
        data = json.dumps({"username": "admin", "password": "admin"}).encode("utf-8")
        try:
            # water 登录是**页面路由** POST /login（表单提交），非 /api/login
            form = urllib.parse.urlencode(
                {"username": "admin", "password": "admin"}).encode("utf-8")
            req = urllib.request.Request(WATER + "/login", data=form,
                                         headers={"Content-Type":
                                                  "application/x-www-form-urlencoded"})
            with op.open(req, timeout=8) as r:
                st = r.status
                body = r.read()
            rec("water POST /login 返回 200", st == 200, f"{st}, {len(body)} 字节")
            has_cookie = any(c.name == "session" for c in cj)
            rec("water 登录后会话 Cookie 已下发", has_cookie,
                str([c.name for c in cj]))
            if has_cookie:
                try:
                    with op.open(WATER + "/api/tenants", timeout=8) as r2:
                        st2 = r2.status
                        b2 = r2.read()
                    rec("带会话查询租户列表返回 200", st2 == 200, f"{st2}")
                    if st2 == 200:
                        jj = json.loads(b2.decode("utf-8"))
                        data = jj.get("data")
                        n = len(data) if isinstance(data, list) else -1
                        rec("租户列表含真实数据", n > 0, f"{n} 条")
                except Exception as e:
                    rec("带会话查询租户列表", False, repr(e))
        except urllib.error.HTTPError as e:
            rec("water POST /api/login 返回 200", False, f"status={e.code}")
        except Exception as e:
            rec("water POST /api/login 返回 200", False, repr(e))

    finally:
        print("\n7) 停止服务（terminate，不用 taskkill /F）")
        for name, p in (("water", water_proc), ("lease", lease_proc)):
            if p is None:
                continue
            try:
                p.terminate()
                p.wait(timeout=10)
                print(f"     {name} 已停止 (exit={p.returncode})")
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        time.sleep(1.5)

    print("\n" + "=" * 66)
    n_fail = len([1 for _, ok, _ in results if not ok])
    print("行为层结果：%d 项通过，%d 项失败" % (len(results) - n_fail, n_fail))
    for name, ok, detail in results:
        if not ok:
            print("  [FAIL] %s  %s" % (name, detail))
    print("=" * 66)
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
