# -*- coding: utf-8 -*-
"""PDF 导出安全回归（R-01）

背景：reportlab <= 3.6.12 的 Paragraph 会解析类 XML 标记，其 rl_safe_eval 存在
代码注入漏洞（CVE-2023-33733），构造 <font color="..."> 一类内容可执行任意代码。
本模块验证两件事：
  ① 版本护栏：reportlab 必须 >= 3.6.13（否则测试失败，阻止降级）；
  ② 代码加固：excel_utils 送入 Paragraph 的文本已 XML 转义，标记不再被解析。

运行：python test_pdf_security.py
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

PASS, FAIL = [], []


def check(name, cond, extra=""):
    if cond:
        PASS.append(name)
        print(f"  [OK ] {name}")
    else:
        FAIL.append(name)
        print(f"  [FAIL] {name} {extra}")


# 恶意形态样本：仅用于验证「不会被当作标记执行」，不含任何真实攻击载荷
HOSTILE = '<b>粗体</b><font color="red">红字</font><a href="x">链接</a>'
SPECIAL = '测试&特殊<字符>边界'


print("=" * 60)
print("1. reportlab 版本护栏（CVE-2023-33733）")
import reportlab
ver = tuple(int(x) for x in reportlab.Version.split(".")[:3])
check(f"reportlab 版本 {reportlab.Version} >= 3.6.13", ver >= (3, 6, 13),
      f"当前 {reportlab.Version} 仍在 CVE-2023-33733 影响范围内，请升级")

print("=" * 60)
print("2. _pdf_text 转义行为")
from excel_utils import _pdf_text

check("None -> 空串", _pdf_text(None) == "")
check("空串 -> 空串", _pdf_text("") == "")
esc = _pdf_text(SPECIAL)
check("& < > 已转义", "&amp;" in esc and "&lt;" in esc and "&gt;" in esc, esc)
check("可见字符未被改动", "测试" in esc and "特殊" in esc and "字符" in esc, esc)
check("数字/None 安全", _pdf_text(123) == "123" and _pdf_text(0) == "0")

print("=" * 60)
print("3. Paragraph 不再解析标记（加固核心）")
from reportlab.platypus import Paragraph
from reportlab.lib.styles import getSampleStyleSheet

st = getSampleStyleSheet()["Normal"]


def rendered_text(p):
    """Paragraph 渲染后的可见文本 = 各 frag 文本拼接。

    注意：Paragraph.text 返回的是「原始输入串」而非解码结果，不能用它判断；
    真正能反映渲染结果的是 frags 文本拼接。标记若被解析，标签会被剥离，
    因此「拼接结果 == 原文」即证明标记未被解析。
    """
    return "".join(getattr(f, "text", "") for f in p.frags)


raw_render = rendered_text(Paragraph(HOSTILE, st))
check("对照组：直接送入会被解析（标签被剥离，证明风险真实存在）",
      raw_render != HOSTILE, f"raw_render={raw_render!r}")

safe_render = rendered_text(Paragraph(_pdf_text(HOSTILE), st))
check("加固后：标记不再被解析（渲染文本 == 原文，标签原样保留）",
      safe_render == HOSTILE, f"safe_render={safe_render!r}")

sp_render = rendered_text(Paragraph(_pdf_text(SPECIAL), st))
check("加固后：特殊字符 & < > 原样保留（实体正确还原）",
      sp_render == SPECIAL, f"render={sp_render!r}")

# 加固后不应残留任何由载荷产生的颜色/字体属性
payload_attrs = [getattr(f, "color", None) or getattr(f, "fontName", None)
                 for f in Paragraph(_pdf_text(HOSTILE), st).frags]
check("加固后：载荷未注入任何颜色/字体属性",
      not any(a for a in payload_attrs if a and "Sim" not in str(a) and "Helv" not in str(a)),
      f"attrs={payload_attrs}")

print("=" * 60)
print("4. build_pdf 端到端（含恶意形态数据）")
from excel_utils import build_pdf

headers = ["序号", "合同编号", "承租方", "备注"]
rows = [
    [1, "HT-001", HOSTILE, SPECIAL],
    [2, "HT-002", "<img src=x onerror=alert(1)>", "正常备注"],
    [3, "HT-003", None, ""],
]
try:
    pdf = build_pdf(headers, rows, title="安全回归测试报表")
    check("生成 PDF 未抛异常", True)
    check("产出为合法 PDF", pdf[:5] == b"%PDF-", f"head={pdf[:8]!r}")
    check("PDF 体积合理", len(pdf) > 1000, f"len={len(pdf)}")
    out = os.path.join(BASE, "_smoke_test", "pdf_security.pdf")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f:
        f.write(pdf)
    print(f"     样本已写入: {out}")
except Exception as e:
    check("生成 PDF 未抛异常", False, f"{type(e).__name__}: {e}")

print("=" * 60)
print(f"结果: 通过 {len(PASS)} / {len(PASS) + len(FAIL)}")
if FAIL:
    print("失败项:")
    for f in FAIL:
        print("  -", f)
    sys.exit(1)
print("全部通过 🎉")
