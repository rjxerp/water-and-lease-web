# -*- coding: utf-8 -*-
"""把 /help 渲染成一份**自包含**的 HTML 预览（内联 CSS/JS + 内联 /api/about 数据）。

为什么需要它：帮助页模板改完后**必须重启服务才看得到**（`app.py` 是 `debug=False`，
Flask 会把 Jinja 的 auto_reload 回退成 False，旧模板被永久缓存），
评审文案时来回重启很烦。本脚本直接从模板渲染，产出一个可双击打开的离线快照。

跑法（项目根）：
    .venv\\Scripts\\python.exe water\\tests\\_make_help_preview.py

落点：工作区根 `帮助页预览-<版本号>.html`（一次性产物，看完可删）。
注意：离线快照里「关于本系统」的数据库大小与数据规模是占位符
（生成时库可能读不到），实际数值以运行中的系统为准 —— 预览顶部有横幅说明。
"""
import json
import os
import sys

WATER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # water/
BASE = os.path.dirname(WATER)                                         # 项目根
sys.path.insert(0, WATER)
os.chdir(WATER)

import app as water_app  # noqa: E402
from version import APP_VERSION  # noqa: E402

with water_app.app.test_client() as c:
    with c.session_transaction() as s:
        s["user"] = {"username": "admin", "role": "管理员", "name": "admin"}
    html = c.get("/help").get_data(as_text=True)
    about = c.get("/api/about").get_json() or {}

# 离线生成时库往往读不到（沙箱 / 服务没起），统计项会是 0 或 None ——
# 直接显示会误导成"库里是空的"，统一换成占位符 + 顶部横幅说明。
counts = about.get("counts") or {}
if (not counts) or all(v in (0, None) for v in counts.values()):
    about["counts"] = {k: "—" for k in counts}
    about["_offline"] = True

css = open(os.path.join(WATER, "static", "style.css"), encoding="utf-8").read()
js = open(os.path.join(WATER, "static", "app.js"), encoding="utf-8").read()

# 内联静态资源（预览文件以 file:// 打开，/static/... 取不到）
html = html.replace('<link rel="stylesheet" href="/static/style.css">',
                    "<style>\n" + css + "\n</style>")
html = html.replace('<script src="/static/app.js"></script>',
                    "<script>\n" + js + "\n</script>")

# /api/about 在 file:// 下也取不到：把真实数据内联，DOMContentLoaded 后再覆盖一次。
# (renderAbout 是 help.html 里顶层 function 声明，会挂到 window 上，可直接调用。)
inject = (
    "<script>\n"
    "window.__ABOUT__ = " + json.dumps(about, ensure_ascii=False) + ";\n"
    "document.addEventListener('DOMContentLoaded', function () {\n"
    "  var b = document.getElementById('about-content');\n"
    "  if (b && window.__ABOUT__ && window.__ABOUT__.system_name) {\n"
    "    renderAbout(window.__ABOUT__, b);\n"
    "  }\n"
    "});\n"
    "</script>\n"
)
html = html.replace("</body>", inject + "</body>")

banner = (
    '<div style="max-width:1080px;margin:14px auto -6px;padding:10px 16px;border-radius:10px;'
    'background:#FFFBEB;border:1px solid #FDE68A;color:#92400E;font-size:13px;line-height:1.6">'
    '📄 这是 <b>帮助页的离线快照</b>（%s），用于不启动服务时预览文案。'
    '「关于本系统」里的数据库大小与数据规模为占位符，实际数值请以运行中的系统为准。'
    '</div>'
) % APP_VERSION
html = html.replace('<div class="hc">', '<div class="hc">' + banner, 1)

html = ("<!-- 本文件是 templates/help.html 的离线快照（%s），由 water/tests/_make_help_preview.py "
        "生成；仅供离线预览，不是系统页面。 -->\n" % APP_VERSION) + html

out = os.path.join(BASE, "帮助页预览-%s.html" % APP_VERSION)
with open(out, "w", encoding="utf-8", newline="") as f:
    f.write(html)
print("已生成:", out)
print("  大小: %.1f KB" % (os.path.getsize(out) / 1024))
print("  内联 CSS:", "<style>" in html, "| 内联 about:", "__ABOUT__" in html)
print("  未解析 Jinja:", ("{{" in html or "{%" in html))
