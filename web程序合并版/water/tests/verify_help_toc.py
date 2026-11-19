# -*- coding: utf-8 -*-
"""帮助页目录「全部折叠 / 全部展开」专项验证。

跑法（项目根）：
    .venv\\Scripts\\python.exe water\\tests\\verify_help_toc.py

覆盖（对应需求里的每一条）：
  [A] 多级嵌套安全 —— 定位只认直接子元素，不再用 querySelector 取最深节点
  [B] 批量折叠 / 展开 —— 一次同步改完所有组，aria-expanded 同步，状态只写一次
  [C] 动画 —— 过渡曲线、时长、visibility 延迟、reduced-motion、跨文件时长一致
  [D] 首帧免闪 —— hc-restore 的加 / 撤顺序与双 rAF
  [E] 记忆与恢复 —— 键名向后兼容、异常兜底、「记住全折叠」不被 scrollspy 掀开
  [F] 视口定位 —— 锚点选择、已可见不跳动、连点只收尾一次
  [G] 只读出口 —— window.__hcToc 不产生副作用
  [H] 既有功能零回归 —— 组头单点、链接平滑滚动、scrollspy、hash 定位、悬浮按钮
  [I] 渲染自检 —— /help 200、无 Jinja 残留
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


TPL = open(os.path.join(WATER, "templates", "help.html"), encoding="utf-8").read()

# ---- 抽 CSS -------------------------------------------------------------
CSS = "\n".join(re.findall(r"<style\b[^>]*>(.*?)</style>", TPL, re.S))

# ---- 抽目录控制器 JS -----------------------------------------------------
m = re.search(r"// 目录：平滑滚动.*?\n\}\)\(\);", TPL, re.S)
ck("A0 能定位到目录控制器 IIFE", m is not None)
JS = m.group(0) if m else ""
ck("A0b 控制器 JS 非空（>2000 字节）", len(JS) > 2000, str(len(JS)))

print()
print("=" * 70)
print("帮助页目录「全部折叠 / 全部展开」专项验证")
print("=" * 70)

# =========================================================== [A] 定位
print("\n[A] 多级嵌套安全的元素定位")
ck("A1 directChild() 已定义", "function directChild(el, cls)" in JS)
ck("A2 用 el.children 逐个比对（不是后代选择器）",
   "const kids = el.children;" in JS and "kids[i].classList.contains(cls)" in JS)
ck("A3 heads / keys 均为 WeakMap",
   "const heads = new WeakMap();" in JS and "const keys = new WeakMap();" in JS)
ck("A4 控制器里彻底不再出现对组头的 querySelector（多级嵌套会误取最深节点）",
   JS.count("querySelector('.hc-toc-group-head')") == 0,
   "命中 %d 次" % JS.count("querySelector('.hc-toc-group-head')"))
ck("A5 组头统一走 heads.get(g)", JS.count("heads.get(") >= 4, str(JS.count("heads.get(")))
ck("A6 状态键退化链完整（data-g -> 组头文字 -> 序号）",
   "(g.dataset && g.dataset.g)" in JS and "(h.textContent || '').trim().slice(0, 16)" in JS
   and "'g' + i" in JS)

group_tags = re.findall(r'<div class="hc-toc-group"[^>]*>', TPL)
gvals = re.findall(r'data-g="([^"]+)"', TPL)
ck("A7 目录共 4 个组", len(group_tags) == 4, str(len(group_tags)))
ck("A8 每个组都有 data-g 且互不重复", len(gvals) == 4 and len(set(gvals)) == 4, str(gvals))
ck("A9 data-g 取值未变（老用户 localStorage 记忆仍能对上）",
   set(gvals) == {"features", "guide", "changelog", "faq"}, str(gvals))

# =========================================================== [B] 批量
print("\n[B] 批量折叠 / 展开")
ck("B1 「全部折叠」绑定 applyAll(true)",
   re.search(r"cAll\.addEventListener\('click', \(\) => applyAll\(true\)\)", JS) is not None)
ck("B2 「全部展开」绑定 applyAll(false)",
   re.search(r"eAll\.addEventListener\('click', \(\) => applyAll\(false\)\)", JS) is not None)
ap = re.search(r"function applyAll\(closed\) \{(.*?)\n  \}", JS, re.S)
ck("B3 applyAll() 已定义", ap is not None)
ap_body = ap.group(1) if ap else ""
ck("B4 折叠时同时挡住 scrollspy 的自动展开", "noAutoExpand = closed;" in ap_body)
ck("B5 一次同步改完所有组（浏览器只算一次最终样式）",
   "groups.forEach(g => setGroup(g, closed));" in ap_body)
ck("B6 状态只写一次 storage", ap_body.count("saveState();") == 1, str(ap_body.count("saveState();")))
ck("B7 批量后调用视口收尾", "queueAnchorKeep();" in ap_body)
ck("B8 setGroup 已去掉第三个 save 参数", "function setGroup(g, closed) {" in JS)

calls = re.findall(r"setGroup\(([^)]*)\)", JS)
calls = [c for c in calls if not c.startswith("g, closed")]  # 去掉定义本身
bad = [c for c in calls if c.count(",") != 1]
ck("B9 全文件里 setGroup 调用都是 2 参", not bad, "异常调用: %s" % bad)
ck("B10 旧的三参写法已清除",
   "setGroup(g, true, true)" not in JS and "setGroup(g, false, true)" not in JS
   and "setGroup(o.group, false, false)" not in JS)
ck("B11 setGroup 内同步 aria-expanded",
   "h.setAttribute('aria-expanded', closed ? 'false' : 'true')" in JS)
ck("B12 aria-expanded 仍挂在组头（不是 aria-hidden 之类）",
   TPL.count('class="hc-toc-group-head"') == 4 and "aria-expanded=\"true\"" in TPL)

# =========================================================== [C] 动画
print("\n[C] 动画与可访问性")
ck("C1 过渡曲线为 Material 标准曲线",
   "transition: grid-template-rows .3s cubic-bezier(.4, 0, .2, 1);" in CSS)
ck("C2 折叠态仍靠 grid-template-rows: 0fr（无需写死高度）",
   ".hc-toc-group.closed .hc-toc-sub { grid-template-rows: 0fr; }" in CSS)
ck("C3 收起时补 visibility:hidden（否则键盘能聚焦到看不见的项）",
   ".hc-toc-group.closed .hc-toc-sub-inner { visibility: hidden;" in CSS)
ck("C4 visibility 延迟到动画结束再切（0s linear .3s）",
   "transition: visibility 0s linear .3s;" in CSS)
ck("C5 基础态显式声明 visibility: visible（放开时立即显示，展开过程不空白）",
   ".hc-toc-sub-inner { overflow: hidden; min-height: 0; visibility: visible;" in CSS)
ck("C6 首帧恢复记忆时两条过渡都停用",
   ".hc-toc-nav.hc-restore .hc-toc-sub," in CSS
   and ".hc-toc-nav.hc-restore .hc-toc-sub-inner { transition: none !important; }" in CSS)
ck("C7 reduced-motion 下关闭过渡",
   "@media (prefers-reduced-motion: reduce) { .hc-toc-sub { transition: none; } }" in CSS)
ck("C8 JS 声明过渡时长常量", "const DURATION = 300;" in JS)

css_dur = re.search(r"transition: grid-template-rows (\.?\d+)s", CSS)
vis_delay = re.search(r"transition: visibility 0s linear (\.?\d+)s", CSS)
ck("C9 能解析出 CSS 过渡时长", css_dur is not None)
if css_dur:
    ck("C10 CSS 过渡时长 == JS DURATION（%.1fs -> %dms）"
       % (float(css_dur.group(1)), float(css_dur.group(1)) * 1000),
       int(round(float(css_dur.group(1)) * 1000)) == 300,
       css_dur.group(1))
    if vis_delay:
        ck("C11 visibility 延迟不早于动画结束",
           float(vis_delay.group(1)) >= float(css_dur.group(1)),
           "%s vs %s" % (vis_delay.group(1), css_dur.group(1)))

ck("C12 prefersReduced() 已定义",
   "function prefersReduced() {" in JS and "prefers-reduced-motion: reduce" in JS)
ck("C13 滚动与延时都尊重 reduced-motion",
   "prefersReduced() ? 'auto' : 'smooth'" in JS
   and "setTimeout(run, prefersReduced() ? 0 : DURATION + 40);" in JS,
   "count=%d" % JS.count("prefersReduced()"))
ck("C14 无动画抖动源：不再有第二个 grid-template-rows 过渡声明",
   CSS.count("transition: grid-template-rows") == 1,
   str(CSS.count("transition: grid-template-rows")))

# =========================================================== [D] 首帧
print("\n[D] 首帧免闪")
i_add = JS.find("nav.classList.add('hc-restore');")
i_restore = JS.find("groups.forEach(g => { if (saved[keys.get(g)]) setGroup(g, true); });")
i_remove = JS.find("nav.classList.remove('hc-restore')")
ck("D1 hc-restore 在恢复记忆之前加上", 0 <= i_add < i_restore, "%d / %d" % (i_add, i_restore))
ck("D2 恢复之后才撤 hc-restore", i_remove > i_restore, "%d / %d" % (i_remove, i_restore))
ck("D3 用双 rAF 撤（单帧会从旧值补间，首帧闪一下）",
   "requestAnimationFrame(() => requestAnimationFrame(() => nav.classList.remove('hc-restore')));" in JS)

# =========================================================== [E] 记忆
print("\n[E] 状态记忆与恢复")
ck("E1 存储键沿用 hc-toc-groups（不丢老用户记忆）", "const STORE_KEY = 'hc-toc-groups';" in JS)
ck("E2 无残留硬编码键名", "localStorage.getItem('hc-toc-groups'" not in JS
   and "localStorage.setItem('hc-toc-groups'" not in JS)
ss = re.search(r"function saveState\(\) \{(.*?)\n  \}", JS, re.S)
ck("E3 saveState 异常兜底（隐私模式不炸页面）",
   ss is not None and "try {" in ss.group(1) and "catch (e) {}" in ss.group(1))
ls = re.search(r"function loadState\(\) \{(.*?)\n  \}", JS, re.S)
ck("E4 loadState 校验解析结果类型", ls is not None and "typeof raw === 'object'" in ls.group(1))
ck("E5 快照键统一走 keys.get(g)", "st[keys.get(g)] = 1;" in JS)
ck("E6 不再直接用 dataset.g 取键（该写法在无 data-g 的组上会存出 undefined 键）",
   re.search(r"st\[\w+\.dataset\.g\]", JS) is None)
ck("E7 allClosed() 有非空保护", "groups.length > 0 && groups.every(g => g.classList.contains('closed'))" in JS)
ck("E8 记忆为「全部折叠」时同步挡下 scrollspy 自动展开",
   "if (allClosed()) noAutoExpand = true;" in JS)

# =========================================================== [F] 视口
print("\n[F] 视口滚动定位")
ck("F1 anchorEl() 已定义", "function anchorEl() {" in JS)
ck("F2 有高亮且所在组已折叠时锚定组头（子项被裁掉，坐标无意义）",
   "(g && g.classList.contains('closed')) ? (heads.get(g) || act) : act" in JS)
ck("F3 无高亮时退到首个可见项", "return heads.get(groups[0]) || null;" in JS)
ck("F4 已可见就不滚动（不制造无谓跳动）", "if (!dy) return;" in JS)
ck("F5 顶栏留白常量存在", "const TOP_PAD = 96;" in JS and "r.top < TOP_PAD" in JS)
ck("F6 连点只让最后一次收尾",
   "let anchorToken = 0;" in JS and "const token = ++anchorToken;" in JS
   and "if (token === anchorToken) keepAnchorVisible();" in JS)
ck("F7 等过渡结束再量几何（DURATION + 40）", "DURATION + 40" in JS)
ck("F8 scrollTo 有老浏览器回退", "catch (e) { window.scrollTo(0, top); }" in JS)
ck("F9 滚动位置不为负", "const top = Math.max(0, y);" in JS)

# =========================================================== [G] 出口
print("\n[G] 只读验证出口")
ck("G1 window.__hcToc 已暴露", "window.__hcToc = {" in JS)
for k in ["groups: groups", "isAllClosed: allClosed", "isAllOpen:", "anchorKey:", "snapshot: snapshot", "storage:"]:
    ck("G2 出口含 %s" % k, k in JS)
gk = JS.find("window.__hcToc = {")
sect = JS[gk:] if gk >= 0 else ""
# 只读 = 不改 class / 不写 storage / 不滚动 / 不写属性；读取（classList.contains、getItem）是允许的
MUTATORS = [".classList.add(", ".classList.remove(", ".classList.toggle(",
            ".setAttribute(", ".setItem(", ".scrollTo(", ".removeChild"]
hit = [x for x in MUTATORS if x in sect]
ck("G3 出口是纯只读（不写 storage / 不改 class / 不滚动）", not hit, "含副作用调用: %s" % hit)
ck("G4 __hcToc 只赋值一次", TPL.count("window.__hcToc = {") == 1)

# =========================================================== [H] 零回归
print("\n[H] 既有功能零回归")
ck("H1 组头单点仍会解除 scrollspy 抑制并翻转自身",
   re.search(r"noAutoExpand = false;\s*\n\s*setGroup\(g, !g\.classList\.contains\('closed'\)\);", JS) is not None)
ck("H2 组头单点仍落盘", re.search(r"setGroup\(g, !g\.classList\.contains\('closed'\)\);\s*\n\s*saveState\(\);", JS) is not None)
ck("H3 链接仍阻止默认跳转", "e.preventDefault();" in JS)
ck("H4 链接仍平滑滚动", "el.scrollIntoView({ behavior: prefersReduced() ? 'auto' : 'smooth', block: 'start' });" in JS)
ck("H5 链接仍写 hash", "history.replaceState(null, '', '#' + id);" in JS)
ck("H6 FAQ 子项仍自动展开", "if (el.tagName === 'DETAILS') el.open = true;" in JS)
ck("H7 scrollspy 触发区间未变", "'-80px 0px -70% 0px'" in JS)
ck("H8 双高亮仍在", "o.a.classList.add('active');" in JS and "h.classList.add('active');" in JS)
ck("H9 setActive 清旧高亮仍在",
   "links.forEach(l => l.classList.remove('active'));" in JS
   and "nav.querySelectorAll('.hc-toc-group-head.active').forEach(h => h.classList.remove('active'));" in JS)
ck("H10 初始 hash 定位保留", "if (location.hash) {" in JS and "const hid = location.hash.slice(1);" in JS)
ck("H11 悬浮按钮 id 与可访问名未变",
   'id="toc-collapse-all" title="全部折叠" aria-label="全部折叠"' in TPL
   and 'id="toc-expand-all" title="全部展开" aria-label="全部展开"' in TPL)
ck("H12 折叠箭头动画仍在", ".hc-toc-group.closed .hc-caret { transform: rotate(-90deg); }" in CSS)
ck("H13 只注入一个目录控制器（没有第二份 IIFE）",
   TPL.count("// 目录：平滑滚动") == 1 and TPL.count("window.__hcToc = {") == 1)

# =========================================================== [I] 渲染
print("\n[I] 渲染自检")
with water_app.app.test_client() as c:
    with c.session_transaction() as s:
        s["user"] = {"username": "admin", "role": "管理员", "name": "admin"}
    r = c.get("/help")
    html = r.get_data(as_text=True)
    ck("I1 /help 返回 200", r.status_code == 200, str(r.status_code))
    ck("I2 渲染后含两个批量按钮",
       'id="toc-collapse-all"' in html and 'id="toc-expand-all"' in html)
    ck("I3 渲染后含控制器出口", "window.__hcToc = {" in html)
    ck("I4 渲染后仍含 4 个目录组", html.count('class="hc-toc-group"') == 4)
    ck("I5 无 Jinja 未解析残留", "{{" not in html and "{%" not in html)
    ck("I6 渲染后 CSS 含新过渡曲线", "cubic-bezier(.4, 0, .2, 1)" in html)
    ck("I7 渲染后 CSS 含 reduced-motion 兜底", "prefers-reduced-motion: reduce" in html)

print("\n" + "=" * 70)
print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
if FAILURES:
    print("失败项：")
    for f in FAILURES:
        print("  -", f)
print("=" * 70)
sys.exit(1 if FAIL else 0)
