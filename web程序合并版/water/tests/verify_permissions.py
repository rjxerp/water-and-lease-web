# -*- coding: utf-8 -*-
"""第三批 Task #21：water 侧**全路由权限矩阵**回归。

评测报告第三批第 3 条「测试补齐」的最后一项 —— 权限矩阵。
（第二批 #13 实现了 `admin_required`，本套件把它变成"每次改动都能自动核对"的断言。）

思路分两层：
  1) **静态层（AST）**：解析 11 个蓝图，找出每个视图函数挂了哪些守卫装饰器，
     得到「应当仅管理员」与「应当登录」两张清单 —— 这是**期望**，不靠人脑背。
  2) **行为层（test_client）**：逐条路由实际打一遍，验证期望成立：
     [A] 认证全覆盖 —— 除 /login /logout 外，每条路由都必须挂守卫（评测已确认 100%，锁死它）
     [B] 未登录 —— 全部 302 回登录页（无一漏网）
     [C] 非管理员（抄表员）—— 标了 admin_required 的路由全部 403；
         /api/ 返回 JSON「需要管理员权限」，页面路由渲染 403 页
     [D] 管理员 —— 已知安全的只读页面不得被 403 误伤（防止守卫挂错地方）
     [E] 抄表员仍可访问抄表/报表/仪表盘（**不过度收紧**，别把"修权限"修成"谁都干不了活"）

**刻意不做的事**：不以管理员身份去打导出 / 下载 / 凭证类 GET 端点 ——
`charges.py` / `readings.py` 里有 `os.startfile`，会真的在服务器上打开 Excel，
自动化测试绝不能触发这种副作用。

隔离方案：全程用 test_client + 伪造 session，不碰真实登录态；数据库只读（失败也不影响
守卫层断言，守卫在进函数体之前就返回了）。
"""
import ast
import glob
import os
import re
import sys

WATER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WATER)
os.chdir(WATER)

import app as water_app  # noqa: E402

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


# ============================================================ 静态层：从蓝图解析期望
ADMIN_FUNCS, LOGIN_FUNCS = set(), set()
for path in sorted(glob.glob(os.path.join(WATER, "blueprints", "*.py"))):
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = set()
        for d in node.decorator_list:
            if isinstance(d, ast.Name):
                names.add(d.id)
            elif isinstance(d, ast.Call) and isinstance(d.func, ast.Name):
                names.add(d.func.id)
        if "admin_required" in names:
            ADMIN_FUNCS.add(node.name)
        if "login_required" in names:
            LOGIN_FUNCS.add(node.name)

app = water_app.app
rules = []          # (rule, methods, endpoint)
for r in app.url_map.iter_rules():
    if r.endpoint == "static":
        continue
    methods = sorted(m for m in r.methods if m in ("GET", "POST"))
    if not methods:
        continue
    rules.append((r.rule, methods, r.endpoint))

all_endpoints = {ep for _, _, ep in rules}
admin_endpoints = {ep for ep in all_endpoints if ep.rsplit(".", 1)[-1] in ADMIN_FUNCS}
login_only_endpoints = {ep for ep in all_endpoints
                        if ep.rsplit(".", 1)[-1] in LOGIN_FUNCS} - admin_endpoints
unguarded = {ep for ep in all_endpoints
             if ep not in admin_endpoints and ep not in login_only_endpoints}

print("=" * 70)
print("Task #21：water 全路由权限矩阵（静态解析 + 行为验证）")
print("=" * 70)
print("\n[0] 静态解析结果")
ck("0a 蓝图共解析出路由 %d 条（>60）" % len(rules), len(rules) > 60, str(len(rules)))
ck("0b 标了 admin_required 的端点 %d 个（>25）" % len(admin_endpoints),
   len(admin_endpoints) > 25, str(len(admin_endpoints)))
ck("0c 仅登录的端点 %d 个（>25）" % len(login_only_endpoints),
   len(login_only_endpoints) > 25, str(len(login_only_endpoints)))
ck("0d 抄表模块 readings 完全不设 admin（抄表员要干活）",
   not any(ep.startswith("readings.") for ep in admin_endpoints))

# ============================================================ 行为层
client = water_app.app.test_client()


def url_of(rule):
    """把 <int:pid> 这类变量段替换成占位值（守卫在进函数体前就返回，值无所谓）"""
    return re.sub(r"<[^>]+>", "1", rule)


EXEMPT_UNGUARDED = {"views.login_page", "views.logout"}

print("\n[A] 认证覆盖：除 /login /logout 外每条路由都必须挂守卫")
ck("A1 无守卫的端点恰好是 {%s}" % ", ".join(sorted(EXEMPT_UNGUARDED)),
   unguarded == EXEMPT_UNGUARDED, "实际: %s" % sorted(unguarded))

print("\n[B] 未登录：全部 302 回登录页（无一漏网）")
bad = []
for rule, methods, ep in rules:
    for m in methods:
        if ep == "views.login_page":
            continue                      # 登录页 GET/POST 都该对未登录放行
        r = client.open(url_of(rule), method=m)
        if r.status_code != 302:
            bad.append("%s %s -> %d" % (m, rule, r.status_code))
ck("B1 %d 条路由 × 未登录 全部 302" % sum(len(m) for _, m, _ in rules),
   not bad, "漏网: %s" % bad[:6])
r = client.get("/login")
ck("B2 未登录访问 /login 是 200（不是 302 死循环）", r.status_code == 200, str(r.status_code))
r = client.get("/logout")
ck("B3 未登录 GET /logout 也安全（302，不是 500）", r.status_code == 302,
   "status=%d" % r.status_code)

print("\n[C] 非管理员（抄表员）：admin_required 路由全部 403")
with client.session_transaction() as s:
    s["user"] = {"username": "clerk", "role": "抄表员", "name": "抄表员"}

bad403, badmsg = [], []
n_api = n_page = 0
for rule, methods, ep in sorted(rules):
    if ep not in admin_endpoints:
        continue
    for m in methods:
        r = client.open(url_of(rule), method=m)
        if r.status_code != 403:
            bad403.append("%s %s -> %d" % (m, rule, r.status_code))
            continue
        if rule.startswith("/api/"):
            n_api += 1
            if r.is_json and "需要管理员权限" not in (r.get_json(silent=True) or {}).get("msg", ""):
                badmsg.append(rule)
        else:
            n_page += 1
ck("C1 抄表员访问 %d 个管理端点全部 403" % len(admin_endpoints), not bad403, "漏拦: %s" % bad403[:6])
ck("C2 /api/ 的 403 都是 JSON 且带中文原因（%d 个）" % n_api, not badmsg, str(badmsg[:4]))
ck("C3 页面路由的 403 走 403.html 而非裸 JSON（%d 个）" % n_page,
   all(not client.get(url_of(rule)).is_json
       for rule, _, ep in rules if ep in admin_endpoints and rule.startswith(("/tenants", "/meters",
                                                                            "/prices", "/charges",
                                                                            "/payments", "/arrears",
                                                                            "/settlements", "/users",
                                                                            "/settings"))))

print("\n[D] 管理员：已知安全的只读页面不得被守卫误伤")
# 必须先把 session 从上面的「抄表员」换回管理员，否则 D 段整段都在拿抄表员身份验证
with client.session_transaction() as s:
    s["user"] = {"username": "admin", "role": "管理员", "name": "admin"}
SAFE_ADMIN_PAGES = ["views.tenants_page", "views.meters_page", "views.prices_page",
                    "views.charges_page", "views.payments_page", "views.arrears_page",
                    "views.settlements_page", "views.users_page", "views.settings_page"]
rule_by_ep = {}
for rule, methods, ep in rules:
    rule_by_ep.setdefault(ep, (rule, methods))
for ep in SAFE_ADMIN_PAGES:
    if ep not in rule_by_ep:
        ck("D:: %s 存在" % ep, False, "路由表里找不到")
        continue
    rule, methods = rule_by_ep[ep]
    if "GET" not in methods:
        continue
    r = client.get(rule)
    ck("D:: 管理员 GET %s 不被 403（实际 %d）" % (rule, r.status_code), r.status_code != 403)

print("\n[E] 抄表员：日常要用的页面不被过度收紧")
with client.session_transaction() as s:
    s["user"] = {"username": "clerk", "role": "抄表员", "name": "抄表员"}
SAFE_CLERK_PAGES = ["views.dashboard", "views.readings_page", "views.reports_page",
                    "views.help_page"]
for ep in SAFE_CLERK_PAGES:
    rule, methods = rule_by_ep[ep]
    if "GET" not in methods:
        continue
    r = client.get(rule)
    ck("E:: 抄表员 GET %s 不被 403（实际 %d）" % (rule, r.status_code), r.status_code != 403)
r = client.get("/tenants")
ck("E:: 抄表员访问主数据页仍被拦（403，不是 200）", r.status_code == 403, str(r.status_code))

print("\n" + "=" * 70)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  -", f)
print("=" * 70)
sys.exit(1 if FAIL else 0)
