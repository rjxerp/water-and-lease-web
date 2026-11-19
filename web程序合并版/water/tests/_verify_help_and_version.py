# -*- coding: utf-8 -*-
"""校验「帮助与关于」页面文案 + 版本号单一源改造（v1.3.6）。

覆盖：
  1. /help 本次同步的 10 处文案
  2. 版本号在 4 个入口一致：/ (base 侧边栏) / /login / /help / /api/about
  3. 运行时代码与模板中不再有硬编码旧版本号

用 Flask 测试客户端 + 伪造登录 session（项目既有约定），不修改业务数据。
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WATER = os.path.join(BASE, "water")
sys.path.insert(0, WATER)
os.chdir(WATER)

import app as water_app  # noqa: E402
from version import APP_VERSION  # noqa: E402

flask_app = water_app.app
OLD_VER = "v1.3.5"

HELP_TEXT = [
    "v1.3.6 · 收款表版式与批量收费日期",
    "批量收费日期填错？",
    "含当期电表「上次 / 当前读数」",
    "（弹窗可指定本次「收费日期」）",
    "此时会弹出「批量收费 · 收费日期」窗口",
    "批量收费会先弹出「收费日期」窗口",
    'id="log-20260930"',
    "「制作收款表」版式对齐参考文件",
    "欠费管理「批量收费」新增收费日期窗口",
    'id="faq-batch-date"',
    "批量收费时「收费日期」填错了怎么办？",
    "hc-about-note-t",
]
GONE_TEXT = [
    "支持导出费用表与「制作收款表」。",
    "支持单条收费、勾选后一键批量收费、导出欠费明细表。",
]


def main():
    bad = 0
    with flask_app.test_client() as c:
        with c.session_transaction() as s:
            s["user"] = {"username": "admin", "role": "admin", "name": "admin"}

        print("APP_VERSION =", APP_VERSION)

        print("\n[1] GET /help 文案")
        r = c.get("/help")
        html = r.get_data(as_text=True)
        print("    状态", r.status_code, "|", len(html.encode("utf-8")), "字节")
        if r.status_code != 200:
            bad += 1
        for t in HELP_TEXT:
            ok = t in html
            print(("    OK   " if ok else "    MISS ") + t)
            bad += 0 if ok else 1
        for old in GONE_TEXT:
            gone = old not in html
            print(("    OK   旧文案已替换: " if gone else "    STILL ") + old)
            bad += 0 if gone else 1

        print("\n[2] 版本号 4 个入口一致")
        for label, url, needles in [
            ("/help  ", "/help", ["版本 " + APP_VERSION,
                                  "当前版本 <b>" + APP_VERSION + "</b>",
                                  "版本说明（" + APP_VERSION + "）"]),
            ("/login ", "/login", ["Web 版 " + APP_VERSION + " · 邵阳市综合贸易总公司"]),
            ("/      ", "/", ["Web 版 " + APP_VERSION]),
        ]:
            h = c.get(url).get_data(as_text=True)
            for nd in needles:
                ok = nd in h
                print(("    OK   " if ok else "    MISS ") + label + " :: " + nd)
                bad += 0 if ok else 1

        j = c.get("/api/about").get_json() or {}
        ok = j.get("version") == APP_VERSION
        print(("    OK   " if ok else "    MISS ") + "/api/about :: version=" + str(j.get("version")))
        bad += 0 if ok else 1
        ok = j.get("system_name") == "水电费管理系统（Web 版）"
        print(("    OK   " if ok else "    MISS ") + "/api/about :: system_name=" + str(j.get("system_name")))
        bad += 0 if ok else 1

    print("\n[3] 旧版本号残留（v1.3.5 只允许出现在有意保留的历史引用里）")
    # 红线：下列 v1.3.5 是**历史事实**，改了会出问题或等于撒谎，禁止顺手替换 ——
    #   core/web_data.py ×3  : 第 5 行是「与桌面版 v1.3.5 数据模型保持一致」的标注；
    #                          第 254/256 行是历史库目录名
    #                          「水电费管理系统 v1.3.5-202608172016」，改了连不上旧库
    #   templates/help.html ×4: 2026-09-29 与 2026-09-05 两条 changelog 的版本标签
    #                          （左侧目录锚点 2 处 + 正文标签 2 处）
    # 判定改为「数量必须恰好等于允许值」：既能拦新增误用，也能拦"顺手改掉历史"。
    # （原断言要求这两个文件里 0 处 v1.3.5，等于把红线当违规，必然每跑必红。）
    ALLOWED_OLD_VER = {"core/web_data.py": 3, "templates/help.html": 4}
    for rel in ["app.py", "blueprints/views.py", "core/web_data.py",
                "templates/base.html", "templates/login.html", "templates/help.html"]:
        txt = open(os.path.join(WATER, rel.replace("/", os.sep)), encoding="utf-8").read()
        n = txt.count(OLD_VER)
        want = ALLOWED_OLD_VER.get(rel, 0)
        ok = n == want
        print("    %s %s :: 出现 %d 处（允许 %d 处）"
              % ("OK  " if ok else "BAD ", rel, n, want))
        bad += 0 if ok else 1

    print("\n结果:", "全部通过" if bad == 0 else "有 %d 项未通过" % bad)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
