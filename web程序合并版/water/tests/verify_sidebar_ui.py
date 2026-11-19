# -*- coding: utf-8 -*-
"""侧边栏底部「用户区」UI 一致性回归（2026-10-03 新增，Task #21 同源）。

跑法（项目根）：
    .venv\\Scripts\\python.exe water\\tests\\verify_sidebar_ui.py

防的是什么（三条红线，全部机器可查，不靠人记）：
  [A] 「修改密码」必须与用户名 / 角色**同一行、位于 .user-card 之内、且在 .user-meta 之后**
      —— 防止以后有人又把它挪回 .sidebar-foot 的独立一行。
  [B] 窄屏（<=900px）**只能隐藏文字，不能隐藏按钮本身**
      —— 曾经为了塞进 68px 图标栏把整个 .pwd-btn display:none，
         结果窄屏下根本没有改密入口（功能性回归，只能靠 .user-card 纵向堆叠 + 图标解决）。
  [C] 样式协调项：字号 / 颜色与相邻 .user-role 同源，且未沿用 .logout-btn 的红色危险态。
"""
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WATER = os.path.join(BASE, "water")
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


# ---------------------------------------------------------------- 工具
def extract_div(html, start):
    """从 start（指向 '<div ...>'）起，返回该 div 的完整片段（含标签，按嵌套计数配对）。"""
    if start < 0:
        return ""
    depth = 0
    i = start
    tag = re.compile(r"<(/?)div\b[^>]*?(/?)>", re.I)
    while True:
        m = tag.search(html, i)
        if not m:
            return html[start:]
        if m.group(1) == "/":
            depth -= 1
            if depth == 0:
                return html[start:m.end()]
        elif m.group(2) != "/":
            depth += 1
        i = m.end()


def media_block(css, header):
    """取出 @media (max-width: 900px) { ... } 的整块内容（花括号配对）。"""
    i = css.find(header)
    if i < 0:
        return ""
    j = css.find("{", i)
    depth = 0
    k = j
    while k < len(css):
        if css[k] == "{":
            depth += 1
        elif css[k] == "}":
            depth -= 1
            if depth == 0:
                return css[j + 1:k]
        k += 1
    return ""


def rule_body(css, selector):
    """取某个扁平的 `selector { ... }` 规则体。"""
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


def hidden_selectors(block):
    """列出块内所有写了 display:none 的选择器（展开逗号列表）。"""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", block):
        sel, body = m.group(1).strip(), m.group(2)
        if re.search(r"display:\s*none", body):
            out.extend(s.strip() for s in sel.split(",") if s.strip())
    return out


print("=" * 70)
print("侧边栏用户区 UI 一致性回归")
print("=" * 70)

tpl = open(os.path.join(WATER, "templates", "base.html"), encoding="utf-8").read()
css = open(os.path.join(WATER, "static", "style.css"), encoding="utf-8").read()

# ---------------------------------------------------------------- [A] 结构
print("\n[A] 「修改密码」的位置红线（同一行 / 在卡片内 / 在用户信息之后）")
with water_app.app.test_client() as c:
    with c.session_transaction() as s:
        s["user"] = {"username": "admin", "role": "管理员", "name": "admin"}
    r = c.get("/help")
    html = r.get_data(as_text=True)

ck("A0 页面 200", r.status_code == 200, str(r.status_code))

foot = extract_div(html, html.find('<div class="sidebar-foot">'))
card = extract_div(foot, foot.find('<div class="user-card">'))
ck("A1 能定位 .sidebar-foot", bool(foot))
ck("A2 能定位 .user-card", bool(card))
ck("A3 卡片内含 .user-meta（用户信息文字标签）", 'class="user-meta"' in card)
ck("A4 卡片内含 .pwd-btn（修改密码已进卡片）", 'class="pwd-btn"' in card)
ck("A5 .pwd-btn 在 .user-meta **之后**（同一行、置于其后）",
   card.find('class="user-meta"') < card.find('class="pwd-btn"'))
ck("A6 .pwd-btn 在 .user-avatar 之后", card.find('user-avatar') < card.find('class="pwd-btn"'))
ck("A7 退出登录**不在**卡片内（仍是 footer 的独立一行）", "logout-btn" not in card)
ck("A8 footer 里 logout-btn 恰好一处", foot.count('class="logout-btn"') == 1)
ck("A9 旧位置已清干净（不再有挂在 .logout-btn 上的修改密码）",
   'logout-btn" onclick="openPwdModal' not in html)
ck("A10 模板源文件不再出现旧的写法",
   'class="logout-btn" onclick="openPwdModal()"' not in tpl)

# ---------------------------------------------------------------- [B] 窄屏
print("\n[B] 窄屏（<=900px）：只隐藏文字，不隐藏按钮")
mq = media_block(css, "@media (max-width: 900px)")
ck("B0 能定位 900px 媒体查询", bool(mq))
hidden = hidden_selectors(mq)

ck("B1 窄屏隐藏的是 .pwd-txt（文字）", ".pwd-txt" in hidden, str(hidden))
ck("B2 窄屏隐藏的是 .logout-txt（文字）", ".logout-txt" in hidden)
ck("B3 **.pwd-btn 本身没有被 display:none**（改密入口不能消失）",
   ".pwd-btn" not in hidden, "被隐藏: %s" % hidden)
ck("B4 **.logout-btn 本身没有被 display:none**", ".logout-btn" not in hidden)
ck("B5 窄屏显示 .pwd-ico 图标", ".pwd-ico" in mq and "display: inline" in mq)
ck("B6 窄屏显示 .logout-ico 图标", ".logout-ico" in mq)
ck("B7 窄屏 .user-card 改纵向堆叠（头像 → 图标按钮）",
   "flex-direction: column" in rule_body(mq, ".user-card"))
ck("B8 窄屏 .pwd-btn 复位 margin-left（纵向下 auto 会顶到右边）",
   "margin-left: 0" in rule_body(mq, ".pwd-btn"))
ck("B9 宽屏默认隐藏两个图标（保持纯文字观感）",
   "display: none" in rule_body(css, ".pwd-ico")
   and "display: none" in rule_body(css, ".logout-ico"))

# 可点性 + 无障碍名
ck("B10 .pwd-btn 是 button[type=button] 且带 onclick",
   re.search(r'<button type="button" class="pwd-btn"[^>]*onclick="openPwdModal\(\)"', html) is not None)
ck("B11 .logout-btn 是指向 /logout 的链接",
   re.search(r'<a href="[^"]*logout" class="logout-btn"', html) is not None)
ck("B12 窄屏文字隐藏后仍有无障碍名 .pwd-btn[aria-label]",
   'class="pwd-btn"' in html and 'aria-label="修改登录密码"' in html)
ck("B13 窄屏文字隐藏后仍有无障碍名 .logout-btn[aria-label]",
   'class="logout-btn" aria-label="退出登录"' in html)
ck("B14 图标对读屏软件隐藏（aria-hidden）",
   html.count('class="pwd-ico" aria-hidden="true"') == 1
   and html.count('class="logout-ico" aria-hidden="true"') == 1)

# ---------------------------------------------------------------- [C] 样式协调
print("\n[C] 样式与相邻用户信息协调")
pwd = rule_body(css, ".pwd-btn")
role = rule_body(css, ".user-role")
ck("C0 取到 .pwd-btn / .user-role 规则体", bool(pwd) and bool(role))
ck("C1 .pwd-btn 字号 11.5px（贴 .user-role 的 11px）",
   "font-size: 11.5px" in pwd and "font-size: 11px" in role)
ck("C2 文字色与 .user-role 同源色阶 183,195,217",
   "183, 195, 217" in pwd and "183, 195, 217" in role)
ck("C3 用 margin-left:auto 顶到右缘（不写死像素值，避免与 gap 叠加）",
   "margin-left: auto" in pwd)
ck("C4 继承页面字体（button 默认是系统字体，必须 inherit）",
   "font-family: inherit" in pwd)
ck("C5 键盘焦点可见", ".pwd-btn:focus-visible" in css)
ck("C6 修改密码**未**沿用 .logout-btn（那是红色危险态）",
   'class="pwd-btn"' in html and 'class="pwd-btn logout-btn"' not in html)
ck("C7 .logout-btn 原有的红色悬停仍在（退出登录语义未丢）",
   ".logout-btn:hover { background: rgba(239, 68, 68, .18)" in css)
ck("C8 .pwd-btn 悬停不是红色", ".pwd-btn:hover" in css and "239, 68, 68" not in rule_body(css, ".pwd-btn:hover"))

# ---------------------------------------------------------------- [D] 收尾
print("\n[D] 渲染与语法自检")
ck("D1 无 Jinja 残留", "{{" not in html and "{%" not in html)
ck("D2 CSS 花括号配平", css.count("{") == css.count("}"),
   "%d vs %d" % (css.count("{"), css.count("}")))
ck("D3 模板 div 配平", len(re.findall(r"<div\b", tpl)) == tpl.count("</div>"))
ck("D4 侧边栏仍渲染出用户名与角色",
   'class="user-name">admin<' in html and 'class="user-role">管理员<' in html)

print("\n" + "=" * 70)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  -", f)
print("=" * 70)
sys.exit(1 if FAIL else 0)
