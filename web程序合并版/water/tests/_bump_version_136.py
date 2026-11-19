# -*- coding: utf-8 -*-
"""water 版本号 v1.3.5 -> v1.3.6，并落地「版本号单一源」改造。

单一源：water/version.py（本次新建）
  - Python 侧：from version import APP_NAME, APP_VERSION
  - 模板侧：app.py 的 inject_user() 注入 version，模板写 {{ version }}

沙箱约定：会话前已存在的文件禁直接写，走 X.new -> 校验 -> 备份 -> 删原 -> 落原名。
"""
import os
import py_compile
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

R = {}

# ============ water/app.py ============
R["water/app.py"] = [
    ("from core import web_data as wd\n",
     "from core import web_data as wd\nfrom version import APP_VERSION\n"),
    ('"db_path": wd.DB_PATH, "version": "v1.3.5"}',
     '"db_path": wd.DB_PATH, "version": APP_VERSION}'),
]

# ============ water/blueprints/views.py ============
# help_page 不再硬编码版本号：version 由 inject_user() 上下文处理器统一注入
R["water/blueprints/views.py"] = [
    ('return render_template("help.html", db_path=wd.DB_PATH, version="v1.3.5")',
     'return render_template("help.html", db_path=wd.DB_PATH)'),
]

# ============ water/core/web_data.py ============
R["water/core/web_data.py"] = [
    ("from threading import Lock\n",
     "from threading import Lock\n\nfrom version import APP_NAME, APP_VERSION\n"),
    ('        "system_name": "水电费管理系统（Web 版）",\n        "version": "v1.3.5",',
     '        "system_name": APP_NAME,\n        "version": APP_VERSION,'),
]

# ============ 模板 ============
R["water/templates/base.html"] = [
    ('<div class="brand-sub">Web 版 v1.3.5</div>',
     '<div class="brand-sub">Web 版 {{ version }}</div>'),
]

R["water/templates/login.html"] = [
    ('<div class="login-sub">Web 版 v1.3.5 · 邵阳市综合贸易总公司</div>',
     '<div class="login-sub">Web 版 {{ version }} · 邵阳市综合贸易总公司</div>'),
]

R["water/templates/help.html"] = [
    ('<span class="hc-tag">版本 v1.3.5</span>',
     '<span class="hc-tag">版本 {{ version }}</span>'),
    ('<p class="hc-card-lead">当前版本 <b>v1.3.5</b>。以下为近期重要更新：</p>',
     '<p class="hc-card-lead">当前版本 <b>{{ version }}</b>。以下为近期重要更新：</p>'),
    ('<div class="hc-about-note-t">版本说明（v1.3.5）</div>',
     '<div class="hc-about-note-t">版本说明（{{ version }}）</div>'),
    # 目录：09-30 那条属于本次发布的 v1.3.6
    ('<a href="#log-20260930">v1.3.5 · 收款表版式与批量收费日期</a>',
     '<a href="#log-20260930">v1.3.6 · 收款表版式与批量收费日期</a>'),
    # changelog：09-30 条目版本标签
    ('<div class="hc-log-meta"><span class="hc-log-ver">v1.3.5</span>'
     '<span class="hc-log-date">2026-09-30</span>',
     '<div class="hc-log-meta"><span class="hc-log-ver">v1.3.6</span>'
     '<span class="hc-log-date">2026-09-30</span>'),
]


def patch(rel):
    path = os.path.join(ROOT, rel.replace("/", os.sep))
    new = path + ".new"
    bak = path + ".pre-ver136.bak"
    raw = open(path, "rb").read()
    text = raw.decode("utf-8")
    for i, (old, rep) in enumerate(R[rel], 1):
        n = text.count(old)
        if n != 1:
            print("  FAIL %s R%d 匹配 %d 次" % (rel, i, n))
            return False
        text = text.replace(old, rep, 1)
    with open(new, "wb") as f:
        f.write(text.encode("utf-8"))
    if rel.endswith(".py"):
        try:
            py_compile.compile(new, cfile=new + ".pyc", doraise=True)
        except py_compile.PyCompileError as e:
            print("  FAIL %s 语法错误: %s" % (rel, e))
            return False
        os.remove(new + ".pyc")
    shutil.copy2(path, bak)
    os.remove(path)
    shutil.copy2(new, path)
    os.remove(new)
    print("  OK   %-32s %d 处  (%d -> %d 字节)" % (rel, len(R[rel]), len(raw), os.path.getsize(path)))
    return True


def main():
    ok = True
    for rel in R:
        print("[patch]", rel)
        if not patch(rel):
            ok = False
    print("\n结果:", "全部成功" if ok else "有失败")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
