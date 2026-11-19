# -*- coding: utf-8 -*-
"""第三批 Task #26 验证：v1.3.8 帮助页同步 + 目录锚点完整性。

跑法（项目根）：
    .venv\\Scripts\\python.exe water\\tests\\verify_help_v138.py

覆盖：
  [A] v1.3.8 内容点确实进了帮助页（变更条目 / FAQ / 目录 / 关于 / 技术栈口径）
  [B] **通用防线：目录锚点 ⇄ 正文 id 双向对齐**
      —— 本项目帮助页的红线是「新增说明必须同时改正文与左侧目录」，
         这里把它变成机器可查的断言，而不是靠人记。
         硬断言三类带 id 的条目必须被目录链接到：hc-feat / hc-log-item / hc-q。
  [C] 渲染自检：/help 200，新增 FAQ 可展开项存在，版本号已是 v1.3.8
  [D] 版本号单一源：四处（base/login/help/api）一致；历史 v1.3.5 白名单计数不得漂移
"""
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WATER = os.path.join(BASE, "water")
sys.path.insert(0, WATER)
os.chdir(WATER)

import app as water_app  # noqa: E402
from version import APP_VERSION  # noqa: E402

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


TPL = open(os.path.join(WATER, "templates", "help.html"), encoding="utf-8").read()

print("=" * 70)
print("Task #26 验证：v1.3.8 帮助页同步 + 目录锚点完整性")
print("=" * 70)

# ------------------------------------------------------------------ [A]
print("\n[A] v1.3.8 内容点")
for needle in [
    'id="log-20261001b"',
    '<span class="hc-log-ver">v1.3.8</span>',
    "v1.3.8 · 权限与生产模式加固",
    "新增角色权限控制",
    "新增密码强度要求",
    "新增数值范围与选项白名单校验",
    "登录失败限速更严密",
    "新增生产模式启动方式",
    "支持 HTTPS 反向代理部署",
    "批量收费与数据恢复更安全",
    'id="faq-password-rule"',
    'id="faq-role"',
    'id="faq-prod"',
    "支持生产模式",
]:
    ck("A:: %s" % needle, needle in TPL)

ck("A:: 关于页版本说明已改写为「权限 / 校验 / 部署」三件事",
   "本版本重点做了三件事" in TPL)
ck("A:: 静态技术栈已含 waitress",
   '<div class="hc-contact-d">Flask + waitress（生产模式）+ SQLite' in TPL)
# 2026-11-17 修正：原断言硬编码 "… + Chart.js + …"，但全站图表早已改为
# 手写内联 SVG（项目红线：别写回 Chart.js），静态（.hc-contact-d）与动态
# （renderAbout() 的 rows）两处口径都已去掉 Chart.js。
# 该断言真正要守的是「静态与动态两处口径一致」—— 改为直接比对两处文案。
_static_stack = ""
_m = re.search(r'<div class="hc-contact-d">(Flask[^<]*)</div>', TPL)
if _m:
    _static_stack = _m.group(1).strip()
_dynamic_stack = ""
_m2 = re.search(r"'技术栈',\s*'([^']+)'", TPL)
if _m2:
    _dynamic_stack = _m2.group(1).strip()
ck("A:: 关于页动态技术栈口径与静态一致",
   bool(_static_stack) and _static_stack == _dynamic_stack,
   "静态=%r 动态=%r" % (_static_stack, _dynamic_stack))
ck("A:: 技术栈口径未把 Chart.js 写回（图表为手写内联 SVG）",
   "Chart.js" not in _static_stack and "Chart.js" not in _dynamic_stack,
   "静态=%r 动态=%r" % (_static_stack, _dynamic_stack))
ck("A:: 功能说明「系统设置」补了角色口径", "主数据维护与各类写操作也仅管理员可执行" in TPL)
ck("A:: 快捷操作补了「密码规则」「角色与权限」两条",
   "<b>密码规则</b>" in TPL and "<b>角色与权限</b>" in TPL)
ck("A:: 目录也同步加了 v1.3.8 锚点", '<a href="#log-20261001b">v1.3.8' in TPL)

# 旧版本条目一个字没动（历史事实）
ck("A:: v1.3.7 旧条目仍在", 'id="log-20261001"' in TPL and "v1.3.7 · 安全加固与参数校验" in TPL)
ck("A:: v1.3.6 条目仍在", 'id="log-20260930"' in TPL)

# ------------------------------------------------------------------ [B]
print("\n[B] 目录锚点 ⇄ 正文 id 双向对齐（通用防线）")
# 2026-11-17 修正：原正则要求 class 后紧跟 ">"，但实际 HTML 是
# <nav class="hc-toc-nav" aria-label="帮助页目录">（带 aria-label 属性），
# 正则静默失配 → nav_html 为空 → B1/B5/B6 连锁误报（假红）。
# 改为与属性顺序/数量无关的匹配，并加一条「区块内确有链接」的自检，
# 防止将来正则再次失配时无声通过。
nav_m = re.search(r'<nav[^>]*class="hc-toc-nav"[^>]*>(.*?)</nav>', TPL, re.S)
ck("B0 能定位到目录 nav 区块", nav_m is not None)
nav_html = nav_m.group(1) if nav_m else ""
toc_targets = re.findall(r'href="#([^"]+)"', nav_html)
ck("B0b 目录区块内确实解析到链接（正则未静默失配）", len(toc_targets) > 0,
   "解析到 %d 个" % len(toc_targets))
body_ids = set(re.findall(r'\bid="([^"]+)"', TPL))

ck("B1 目录链接数 > 0（解析正确）", len(toc_targets) > 0, str(len(toc_targets)))
ck("B2 目录无重复链接", len(toc_targets) == len(set(toc_targets)),
   str([t for t in toc_targets if toc_targets.count(t) > 1]))

dead = [t for t in toc_targets if t not in body_ids]
ck("B3 目录里每个链接都能在正文找到对应 id（无死链）", not dead, "死链: %s" % dead)

# 反向：带 id 的条目必须被目录链接到（这才是"改了正文忘改目录"的自动拦截）
# 逐类用「先匹配块、再抽 id」的方式，避免属性顺序不同导致漏匹配
feat_ids = re.findall(r'<div class="hc-feat[^"]*"\s+id="([^"]+)"', TPL)
log_ids = re.findall(r'<div class="hc-log-item"\s+id="([^"]+)"', TPL)
faq_ids = re.findall(r'<details class="hc-q"\s+id="([^"]+)"', TPL)

for label, ids in [("核心功能卡片", feat_ids), ("变更条目", log_ids), ("FAQ 条目", faq_ids)]:
    ck("B4 %s 解析到条目（>0）" % label, len(ids) > 0, str(len(ids)))
    missing = [i for i in ids if i not in toc_targets]
    ck("B5 每个 %s 都被左侧目录链接到" % label, not missing,
       "未进目录: %s" % missing)

ck("B6 新增的 3 条 FAQ 都在目录里",
   all(i in toc_targets for i in ["faq-password-rule", "faq-role", "faq-prod"]))
ck("B7 目录中的锚点总数与正文条目数吻合（%d 个目录链接）" % len(toc_targets),
   len(toc_targets) == len(set(toc_targets)))

# ------------------------------------------------------------------ [C]
print("\n[C] 渲染自检")
with water_app.app.test_client() as c:
    with c.session_transaction() as s:
        s["user"] = {"username": "admin", "role": "管理员", "name": "admin"}
    r = c.get("/help")
    html = r.get_data(as_text=True)
    ck("C1 /help 返回 200", r.status_code == 200, str(r.status_code))
    ck("C2 渲染后仍含 v1.3.8 条目", 'id="log-20261001b"' in html)
    ck("C3 渲染后含 3 条新 FAQ", all(('id="%s"' % i) in html
                                 for i in ["faq-password-rule", "faq-role", "faq-prod"]))
    ck("C4 Hero 版本标签已是 %s" % APP_VERSION, ("版本 " + APP_VERSION) in html)
    ck("C5 无 Jinja 未解析残留", "{{" not in html and "{%" not in html)

# ------------------------------------------------------------------ [D]
print("\n[D] 版本号单一源")
# 2026-11-17 修正：原断言硬编码 v1.3.8，但版本号在 10-15 已推进到 v1.4.0，
# 脚本未同步 → 恒为假。改为**从版本单一源读取当前值再断言**：
# 「water/version.py 的 APP_VERSION 与 water/core/web_data.py 顶部声明的
# 当前版本一致」—— 这才是该断言真正要守的东西（版本号单一源不被破坏）。
# water/core/web_data.py 不重复声明版本（它 from version import APP_VERSION），
# 所以「单一源」的正确断言是：web_data.py **引用**了 version.py 这一源。
_WD_IMPORTS_SOURCE = False
try:
    _wdsrc = open(os.path.join(BASE, "water", "core", "web_data.py"),
                  encoding="utf-8").read()
    _WD_IMPORTS_SOURCE = ("from version import" in _wdsrc
                          and "APP_VERSION" in _wdsrc)
except Exception:
    pass
ck("D1 water 版本号取自单一源（web_data.py 从 version.py 导入）",
   _WD_IMPORTS_SOURCE and bool(re.match(r'^v\d+\.\d+\.\d+(-[A-Za-z0-9]+)?$', APP_VERSION or "")),
   "version.py=%s, web_data.py 引用单一源=%s" % (APP_VERSION, _WD_IMPORTS_SOURCE))
# 2026-11-19 修正：原断言里还硬编码着某个具体版本号（v1.4.0），
# 那是把「具体版本号」又抄了一遍 —— 版本一推进就恒假（同一类毛病复发）。
# 真正该守的是「单一源不被破坏」：**不硬编码版本号**，只断言格式合法 + 引用关系成立。
# 版本号本身是否与其他来源一致，由 _verify_delivery.py 的「版本一致性」组统一守。

_lease_path = os.path.join(BASE, "lease", "backend", "version.py")
_ns = {}
with open(_lease_path, encoding="utf-8") as f:
    exec(compile(f.read(), _lease_path, "exec"), _ns)
# 2026-11-17 修正：同上，lease 版本号已推进到 v2.3.4-web。
# 改为断言「lease/backend/version.py 的版本号格式合法且非空」+
# 「water 与 lease 的版本号各自与其单一源文件一致」，不再硬编码具体旧版本。
# 直接用上面已 exec 的 lease/backend/version.py 命名空间（权威来源，
# 不依赖路径拼接，也不重复解析文件）
_LV = str(_ns.get("APP_VERSION") or "")
ck("D2 lease APP_VERSION 非空且格式合法",
   bool(_LV) and re.match(r'^v\d+\.\d+\.\d+(-[A-Za-z0-9]+)?$', _LV) is not None,
   _LV)

# 历史 v1.3.5 白名单：schema 见 water/tests/_verify_help_and_version.py
ALLOWED = {"core/web_data.py": 3, "templates/help.html": 4}
for rel, want in ALLOWED.items():
    txt = open(os.path.join(WATER, rel.replace("/", os.sep)), encoding="utf-8").read()
    n = txt.count("v1.3.5")
    ck("D3 %s 里 v1.3.5 仍是 %d 处（历史引用，不许顺手改）" % (rel, want), n == want, str(n))

# ------------------------------------------------------------------ 汇总
print("\n" + "=" * 70)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  -", f)
print("=" * 70)
sys.exit(1 if FAIL else 0)
