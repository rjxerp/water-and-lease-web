# -*- coding: utf-8 -*-
"""第三批 · Task #22 验证：生产模式入口（waitress）+ HTTPS 场景的 Cookie/HSTS。

跑法（项目根）：
    .venv\\Scripts\\python.exe water\\tests\\verify_prod_mode.py

覆盖：
  [A] 环境开关解析：SERVER_MODE / TRUST_PROXY / WATER_THREADS / HSTS_MAX_AGE
      （含非法值容错：WATER_THREADS=abc 回退 8、WATER_THREADS=0 夹到 1、HSTS 负数夹到 0）
  [B] SESSION_COOKIE_SECURE 联动：显式环境变量优先；未显式设置时由 HSTS_MAX_AGE>0 推断
  [C] TRUST_PROXY=1 时才挂 ProxyFix（且只包一层）
  [D] serve_application()：生产模式走 waitress 并透传正确参数；未装 waitress 时回退 Flask
  [E] HSTS 响应头只在 HSTS_MAX_AGE>0 时下发（明文站点绝不下发）
  [F] run.py spawn()：prod=False 与历史行为一字不差；prod=True 注入 env / lease 追加参数
  [G] 结构性防线：requirements 声明、start.bat 菜单项、run.py 的 --prod 入口
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WATER = os.path.dirname(HERE)
ROOT = os.path.dirname(WATER)
sys.path.insert(0, WATER)
sys.path.append(ROOT)      # common/probes.py 在项目根下，run.py 的 ensure_waitress 需要它

ENV_KEYS = ["WATER_SERVER", "WATER_THREADS", "TRUST_PROXY", "HSTS_MAX_AGE",
            "SESSION_COOKIE_SECURE", "PORT", "HOST", "SECRET_KEY"]

PASS = FAIL = 0
FAILURES = []


def ck(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] %s" % name)
    else:
        FAIL += 1
        FAILURES.append(name)
        print("  [!!] %s  %s" % (name, detail))


def load_app(env):
    """按给定环境变量重新加载 water/app.py（模块级开关在导入期求值）。"""
    saved = {k: os.environ.get(k) for k in ENV_KEYS}
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    for k, v in env.items():
        os.environ[k] = v
    try:
        for name in list(sys.modules):
            if name == "water_app" or name.split(".")[0] in ("core", "blueprints", "version"):
                del sys.modules[name]
        spec = importlib.util.spec_from_file_location("water_app", os.path.join(WATER, "app.py"))
        mod = importlib.util.module_from_spec(spec)
        # 必须先注册进 sys.modules 再 exec：Flask 用 get_root_path(__name__) 反查
        # 模块所在目录来定位 templates/，模块不在 sys.modules 里就会回退到 cwd，
        # 结果 /login 渲染报 TemplateNotFound（纯测试脚手架的坑，与应用无关）。
        sys.modules["water_app"] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop("water_app", None)
            raise
        return mod
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


print("=" * 66)
print("Task #22 验证：生产模式入口 + HTTPS 场景 Cookie/HSTS")
print("=" * 66)

# ------------------------------------------------------------------ [A]/[B]/[C]
print("\n[A/B/C] 环境开关解析、Cookie 联动、ProxyFix")
m = load_app({})
ck("A1 默认 SERVER_MODE 为空（= 不启用 waitress）", m.SERVER_MODE == "", repr(m.SERVER_MODE))
ck("A2 默认 TRUST_PROXY=False", m.TRUST_PROXY is False)
ck("A3 默认 WATER_THREADS=8", m.WATER_THREADS == 8, str(m.WATER_THREADS))
ck("A4 默认 HSTS_MAX_AGE=0", m.HSTS_MAX_AGE == 0, str(m.HSTS_MAX_AGE))
ck("B1 默认 SESSION_COOKIE_SECURE=False", m.app.config["SESSION_COOKIE_SECURE"] is False)
ck("B2 默认 Cookie 仍 HttpOnly + SameSite=Lax",
   m.app.config["SESSION_COOKIE_HTTPONLY"] is True
   and m.app.config["SESSION_COOKIE_SAMESITE"] == "Lax")
ck("C1 默认未挂 ProxyFix（wsgi_app 就是原对象）",
   type(m.app.wsgi_app).__name__ != "ProxyFix", type(m.app.wsgi_app).__name__)

m2 = load_app({"WATER_SERVER": "waitress", "WATER_THREADS": "16", "TRUST_PROXY": "1"})
ck("A5 WATER_SERVER=waitress 被识别", m2.SERVER_MODE == "waitress")
ck("A6 WATER_THREADS=16 被识别", m2.WATER_THREADS == 16, str(m2.WATER_THREADS))
ck("A7 TRUST_PROXY=1 被识别", m2.TRUST_PROXY is True)
ck("C2 TRUST_PROXY=1 时挂上 ProxyFix", type(m2.app.wsgi_app).__name__ == "ProxyFix",
   type(m2.app.wsgi_app).__name__)
ck("C3 ProxyFix 修正了 scheme/host/for 三个头",
   getattr(m2.app.wsgi_app, "x_proto", None) == 1
   and getattr(m2.app.wsgi_app, "x_host", None) == 1
   and getattr(m2.app.wsgi_app, "x_for", None) == 1)

m3 = load_app({"WATER_THREADS": "abc", "HSTS_MAX_AGE": "-5"})
ck("A8 非法 WATER_THREADS 回退 8", m3.WATER_THREADS == 8, str(m3.WATER_THREADS))
ck("A9 负 HSTS_MAX_AGE 夹到 0", m3.HSTS_MAX_AGE == 0, str(m3.HSTS_MAX_AGE))

m4 = load_app({"WATER_THREADS": "0"})
ck("A10 WATER_THREADS=0 夹到 1（waitress 至少 1 线程）", m4.WATER_THREADS == 1, str(m4.WATER_THREADS))

m5 = load_app({"HSTS_MAX_AGE": "31536000"})
ck("B3 HSTS>0 时自动打开 SESSION_COOKIE_SECURE", m5.app.config["SESSION_COOKIE_SECURE"] is True)

m6 = load_app({"HSTS_MAX_AGE": "31536000", "SESSION_COOKIE_SECURE": "0"})
ck("B4 显式 SESSION_COOKIE_SECURE=0 优先于 HSTS 推断",
   m6.app.config["SESSION_COOKIE_SECURE"] is False)

m7 = load_app({"SESSION_COOKIE_SECURE": "yes"})
ck("B5 显式 SESSION_COOKIE_SECURE=yes 生效（即使无 HSTS）",
   m7.app.config["SESSION_COOKIE_SECURE"] is True)

# ------------------------------------------------------------------ [D]
print("\n[D] serve_application() 服务器选择与参数透传")


class _FakeServe:
    def __init__(self):
        self.calls = []


def _make_fake_waitress(rec):
    import types

    def serve(app, **kw):
        rec.calls.append(kw)

    mod = types.ModuleType("waitress")
    mod.serve = serve
    return mod


rec = _FakeServe()
_orig_waitress = sys.modules.get("waitress")
sys.modules["waitress"] = _make_fake_waitress(rec)
try:
    mw = load_app({"WATER_SERVER": "waitress", "WATER_THREADS": "12"})
    sys.modules["waitress"] = _make_fake_waitress(rec)   # load_app 清了 core/blueprints，不会清 waitress
    got = mw.serve_application()
    ck("D1 生产模式返回 'waitress'", got == "waitress", repr(got))
    ck("D2 waitress.serve 被调用一次", len(rec.calls) == 1, str(len(rec.calls)))
    if rec.calls:
        kw = rec.calls[0]
        ck("D3 threads 透传（12）", kw.get("threads") == 12, repr(kw.get("threads")))
        ck("D4 ident 已收敛为 WaterElectricity（不回版本号）",
           kw.get("ident") == "WaterElectricity", repr(kw.get("ident")))
        ck("D5 未声明可信代理时抹掉 X-Forwarded-*（clear_untrusted_proxy_headers=True）",
           kw.get("clear_untrusted_proxy_headers") is True, repr(kw.get("clear_untrusted_proxy_headers")))
        ck("D6 host/port 来自 HOST/PORT 环境变量",
           kw.get("host") == mw.HOST and kw.get("port") == mw.PORT, "%r %r" % (kw.get("host"), kw.get("port")))

    rec2 = _FakeServe()
    sys.modules["waitress"] = _make_fake_waitress(rec2)
    mt = load_app({"WATER_SERVER": "waitress", "TRUST_PROXY": "1"})
    sys.modules["waitress"] = _make_fake_waitress(rec2)
    mt.serve_application()
    ck("D7 声明可信代理时放行 X-Forwarded-*（False）",
       rec2.calls and rec2.calls[0].get("clear_untrusted_proxy_headers") is False,
       repr(rec2.calls[0].get("clear_untrusted_proxy_headers") if rec2.calls else None))

    # 未装 waitress：应当回退 Flask 自带服务器，而不是抛错
    sys.modules.pop("waitress", None)
    sys.modules["waitress"] = None
    mf = load_app({})                      # 非生产模式
    ran = {}
    mf.app.run = lambda **kw: ran.update(kw)
    ck("D8 非生产模式回退 Flask（返回 'flask'）", mf.serve_application() == "flask")
    ck("D9 Flask 回退仍是 debug=False", ran.get("debug") is False, repr(ran))
finally:
    sys.modules.pop("waitress", None)
    if _orig_waitress is not None:
        sys.modules["waitress"] = _orig_waitress

# ------------------------------------------------------------------ [E]
print("\n[E] HSTS 响应头下发条件")
_orig_waitress2 = sys.modules.get("waitress")
sys.modules.pop("waitress", None)
try:
    mplain = load_app({})
    c = mplain.app.test_client()
    r = c.get("/login")
    ck("E1 明文部署（HSTS_MAX_AGE=0）响应 200", r.status_code == 200, str(r.status_code))
    ck("E2 明文部署绝不下发 Strict-Transport-Security",
       r.headers.get("Strict-Transport-Security") is None,
       repr(r.headers.get("Strict-Transport-Security")))
    ck("E3 基础安全头仍在（nosniff / SAMEORIGIN / Referrer-Policy / X-Robots-Tag）",
       r.headers.get("X-Content-Type-Options") == "nosniff"
       and r.headers.get("X-Frame-Options") == "SAMEORIGIN"
       and r.headers.get("Referrer-Policy") == "same-origin"
       and r.headers.get("X-Robots-Tag") == "noindex, nofollow")

    mhsts = load_app({"HSTS_MAX_AGE": "31536000"})
    r2 = mhsts.app.test_client().get("/login")
    ck("E4 HSTS_MAX_AGE=31536000 时下发 max-age",
       r2.headers.get("Strict-Transport-Security") == "max-age=31536000",
       repr(r2.headers.get("Strict-Transport-Security")))
finally:
    if _orig_waitress2 is not None:
        sys.modules["waitress"] = _orig_waitress2

# ------------------------------------------------------------------ [F]
print("\n[F] run.py spawn()：默认行为不变 / 生产模式注入")
spec = importlib.util.spec_from_file_location("run_mod", os.path.join(ROOT, "run.py"))
run_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_mod)


class _FakePopen:
    def __init__(self, cmd, cwd=None, env=None, **kw):
        self.cmd, self.cwd, self.env = cmd, cwd, env


class _DummySub:
    Popen = _FakePopen

    @staticmethod
    def run(*a, **k):
        raise AssertionError("不应在此触发 pip")


_base_sub = run_mod.subprocess
run_mod.subprocess = _DummySub()
for k in ("WATER_SERVER", "WATER_THREADS"):
    os.environ.pop(k, None)
try:
    w0 = run_mod.spawn("water", "127.0.0.1", 8088)
    ck("F1 默认 water 命令与历史一致", w0.cmd == [sys.executable, "app.py"], repr(w0.cmd))
    ck("F2 默认不注入 WATER_SERVER", "WATER_SERVER" not in w0.env)
    ck("F3 默认不注入 WATER_THREADS", "WATER_THREADS" not in w0.env)
    ck("F4 PORT/HOST 仍按参数注入", w0.env.get("PORT") == "8088" and w0.env.get("HOST") == "127.0.0.1")

    w1 = run_mod.spawn("water", "127.0.0.1", 8088, prod=True, threads=16)
    ck("F5 生产模式注入 WATER_SERVER=waitress", w1.env.get("WATER_SERVER") == "waitress")
    ck("F6 生产模式注入 WATER_THREADS=16", w1.env.get("WATER_THREADS") == "16",
       repr(w1.env.get("WATER_THREADS")))
    ck("F7 生产模式不改命令行（仍 python app.py）", w1.cmd == [sys.executable, "app.py"])

    l0 = run_mod.spawn("lease", "127.0.0.1", 8000)
    ck("F8 默认 lease 不加 --no-server-header", "--no-server-header" not in l0.cmd, repr(l0.cmd))
    l1 = run_mod.spawn("lease", "127.0.0.1", 8000, prod=True)
    ck("F9 生产模式 lease 追加 --no-server-header", l1.cmd[-1] == "--no-server-header", repr(l1.cmd))
    ck("F10 lease 默认参数未被破坏",
       l1.cmd[:6] == [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1"],
       repr(l1.cmd[:6]))
finally:
    run_mod.subprocess = _base_sub

# ensure_waitress：本机已装 waitress，应当直接就绪且不触发安装
ck("F11 已装 waitress 时 ensure_waitress() 返回 True（不装）", run_mod.ensure_waitress() is True)

# ------------------------------------------------------------------ [G]
print("\n[G] 结构性防线")
req = open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8").read()
ck("G1 requirements.txt 声明 waitress", "waitress>=2.1.2" in req)

appsrc = open(os.path.join(WATER, "app.py"), encoding="utf-8").read()
ck("G2 app.py 默认 HSTS 为 0（不发 HSTS）", 'os.environ.get("HSTS_MAX_AGE", "0")' in appsrc)
ck("G3 app.py HSTS 下发被 HSTS_MAX_AGE>0 守卫", "if HSTS_MAX_AGE > 0:" in appsrc)
ck("G4 app.py ProxyFix 被 TRUST_PROXY 守卫", "if TRUST_PROXY:" in appsrc)

runsrc = open(os.path.join(ROOT, "run.py"), encoding="utf-8").read()
ck("G5 run.py 有 --prod / --threads 参数", '"--prod"' in runsrc and '"--threads"' in runsrc)

batsrc = open(os.path.join(ROOT, "start.bat"), "rb").read().decode("gbk")
ck("G6 start.bat 可 GBK 解码（中文菜单不乱码）", bool(batsrc))
ck("G7 start.bat 无裸 LF（CRLF 红线）",
   batsrc.count("\n") - batsrc.count("\r\n") == 0)
ck("G8 start.bat 菜单含 [4] 生产模式", "[4]" in batsrc and "CMD_PROD" in batsrc)
ck("G9 start.bat 有 :do_prod 标签与跳转", ":do_prod" in batsrc and 'if "!choice!"=="4" goto :do_prod' in batsrc)
ck("G10 start.bat 提示语已同步为 0-4", "请输入 0-4 之间的数字" in batsrc)

# ------------------------------------------------------------------ 汇总
print("\n" + "=" * 66)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  -", f)
print("=" * 66)
sys.exit(1 if FAIL else 0)
