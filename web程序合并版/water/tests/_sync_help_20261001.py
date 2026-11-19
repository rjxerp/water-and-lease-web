# -*- coding: utf-8 -*-
"""把 2026-09-30 的两项改动（收款表版式对齐 / 批量收费收费日期窗口）
同步到「帮助与关于」页面 help.html。

沙箱约定：help.html 属会话前已存在文件，禁止直接 Edit/append。
姿势：读原文件 → 内存替换 → 写 help.html.new → 校验 → 备份 → 删原 → 落原名。
"""
import os
import shutil
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(BASE, "templates", "help.html")
NEW = TARGET + ".new"
BAK = TARGET + ".pre-help-sync.bak"

REPLACEMENTS = []

# ---- R1 目录：版本更新说明新增锚点 ----
REPLACEMENTS.append((
    '            <a href="#log-20260929">v1.3.5 · 收款表与手抄单升级</a>',
    '            <a href="#log-20260930">v1.3.5 · 收款表版式与批量收费日期</a>\n'
    '            <a href="#log-20260929">v1.3.5 · 收款表与手抄单升级</a>',
))

# ---- R2 目录：常见问题新增锚点 ----
REPLACEMENTS.append((
    '            <a href="#faq-no-charge">查不到某月费用？</a>',
    '            <a href="#faq-no-charge">查不到某月费用？</a>\n'
    '            <a href="#faq-batch-date">批量收费日期填错？</a>',
))

# ---- R3 核心功能：费用管理 ----
REPLACEMENTS.append((
    '<div class="hc-feat-desc">按抄表数据一键计算当月费用（可重复计算，已有记录会更新）；'
    '显示收费日期、结算日期与缴纳状态；支持导出费用表与「制作收款表」。</div>',
    '<div class="hc-feat-desc">按抄表数据一键计算当月费用（可重复计算，已有记录会更新）；'
    '显示收费日期、结算日期与缴纳状态；支持导出费用表与「制作收款表」'
    '（按《水电费收款表》参考版式生成 12 列 Excel，含当期电表「上次 / 当前读数」）。</div>',
))

# ---- R4 核心功能：欠费管理 ----
REPLACEMENTS.append((
    '<div class="hc-feat-desc">自动列出欠费 &gt; 0 的费用，支持单条收费、勾选后一键批量收费、导出欠费明细表。</div>',
    '<div class="hc-feat-desc">自动列出欠费 &gt; 0 的费用，支持单条收费、勾选后一键批量收费'
    '（弹窗可指定本次「收费日期」）、导出欠费明细表。</div>',
))

# ---- R5 使用指南：第 4 步 收取费用 ----
REPLACEMENTS.append((
    '<div class="hc-step-d">「收费管理」点 <b>＋ 收费</b> 选租户 + 费用月份后自动带出应收 / 已收 / 待收；'
    '或从「欠费管理」勾选多条点 <b>💰 批量收费</b> 一次性收款。每笔收费均可下载 PDF 凭证。</div>',
    '<div class="hc-step-d">「收费管理」点 <b>＋ 收费</b> 选租户 + 费用月份后自动带出应收 / 已收 / 待收；'
    '或从「欠费管理」勾选多条点 <b>💰 批量收费</b> 一次性收款 —— 此时会弹出「收费日期」窗口'
    '（默认当天、可自行修改），确认后该日期统一写入每条收费记录的「收费日期」列。每笔收费均可下载 PDF 凭证。</div>',
))

# ---- R6 使用指南：表格与快捷操作 ----
REPLACEMENTS.append((
    '<div class="hc-tip"><b>批量操作</b>：抄表、费用、收费支持勾选后批量删除；'
    '欠费管理支持勾选后一键批量收费。已计费抄表与已结算记录会被自动跳过并提示。</div>',
    '<div class="hc-tip"><b>批量操作</b>：抄表、费用、收费支持勾选后批量删除；'
    '欠费管理支持勾选后一键批量收费，批量收费会先弹出「收费日期」窗口，可指定本次收款日期。'
    '已计费抄表与已结算记录会被自动跳过并提示。</div>',
))

# ---- R7 版本更新说明：新增 2026-09-30 条目 ----
NEW_LOG = (
    '          <div class="hc-log-item" id="log-20260930">\n'
    '            <div class="hc-log-meta"><span class="hc-log-ver">v1.3.5</span>'
    '<span class="hc-log-date">2026-09-30</span>'
    '<span class="hc-badge hc-badge-opt">优化</span></div>\n'
    '            <ul class="hc-ul">\n'
    '              <li><b>「制作收款表」版式对齐参考文件</b>：表头由 10 列扩展为 12 列，'
    '新增「上次读数 / 当前读数」两列（取当期电表起止读数，与费用计算口径一致）；'
    '标题（水电费收款表（YYYY-MM））、工作表名、宋体字体、浅蓝表头底色、逐列列宽与合计列'
    '（用水量 / 水费 / 用电量 / 电费 / 总费用）均按《水电费收款表》样式逐项对齐。</li>\n'
    '              <li><b>欠费管理「批量收费」新增收费日期窗口</b>：点击批量收费先弹出'
    '「批量收费 · 收费日期」窗口（默认当天、可输入或日历选择），校验通过后把该日期统一写入'
    '每条收费记录的「收费日期」列；日期为空、格式不对或不是真实日历日（如 2026-02-30）时，'
    '窗口内红字提示并拦截提交，窗口保留供修改。</li>\n'
    '            </ul>\n'
    '          </div>\n'
)
REPLACEMENTS.append((
    '          <div class="hc-log-item" id="log-20260929">',
    NEW_LOG + '          <div class="hc-log-item" id="log-20260929">',
))

# ---- R8 常见问题：新增「批量收费日期填错」 ----
NEW_FAQ = (
    '          <details class="hc-q" id="faq-batch-date">'
    '<summary>批量收费时「收费日期」填错了怎么办？</summary>'
    '<div class="hc-a">该日期会写入本次批量生成的每条收费记录的「收费日期」列。'
    '若填错，可到「收费管理」删除本次生成的收费记录后重新收费；'
    '若所属月份已结算被锁定，需先到「结算管理」删除该月结算记录解除锁定再操作。'
    '<b>注意</b>：日期须为真实存在的日历日（YYYY-MM-DD），'
    '像 2026-02-30 这种格式正确但日期不存在的输入同样会被拦截。</div></details>\n'
)
REPLACEMENTS.append((
    '          <details class="hc-q" id="faq-backup">',
    NEW_FAQ + '          <details class="hc-q" id="faq-backup">',
))

# ---- R9 关于本系统：补静态「版本说明」 ----
NEW_ABOUT = (
    '        <div id="about-content"><!-- 由 /api/about 动态填充 --></div>\n'
    '        <div class="hc-about-note">\n'
    '          <div class="hc-about-note-t">版本说明（v1.3.5）</div>\n'
    '          <p>本版本在既有模块基础上完成两项改进：<b>费用管理「制作收款表」</b>'
    '按《水电费收款表》参考样式全面对齐（12 列、含当期电表起止读数、标题/字体/列宽/合计一致）；'
    '<b>欠费管理「批量收费」</b>新增可指定「收费日期」的窗口，确认后统一写入收费记录。'
    '逐条变更记录见左侧「版本更新说明」。</p>\n'
    '        </div>'
)
REPLACEMENTS.append((
    '        <div id="about-content"><!-- 由 /api/about 动态填充 --></div>',
    NEW_ABOUT,
))

# ---- R10 样式：关于区静态说明块 ----
REPLACEMENTS.append((
    '.hc-about-grid .row .v.mono { font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace; font-size: 12px; }',
    '.hc-about-grid .row .v.mono { font-family: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace; font-size: 12px; }\n'
    '.hc-about-note { margin-top: 14px; padding: 12px 14px; background: var(--primary-50); border: 1px solid var(--primary-200); border-radius: var(--radius-sm); font-size: 12.5px; color: var(--text-secondary); line-height: 1.75; }\n'
    '.hc-about-note-t { font-size: 13px; font-weight: 700; color: var(--text); margin-bottom: 5px; }\n'
    '.hc-about-note b { color: var(--text); }',
))


def main():
    raw = open(TARGET, "rb").read()
    text = raw.decode("utf-8")

    for i, (old, new) in enumerate(REPLACEMENTS, 1):
        n = text.count(old)
        if n != 1:
            print("FAIL R%d: 匹配 %d 次（应为 1）" % (i, n))
            print("  old[:90]=", old[:90])
            return 1
        text = text.replace(old, new, 1)
        print("OK  R%d 已替换" % i)

    # 写新文件（新名允许）
    with open(NEW, "wb") as f:
        f.write(text.encode("utf-8"))

    # 校验：新文件可读、关键锚点存在、无 NUL
    chk = open(NEW, "rb").read().decode("utf-8")
    for token in ('id="log-20260930"', 'id="faq-batch-date"', 'hc-about-note-t',
                  'href="#log-20260930"', 'href="#faq-batch-date"'):
        if token not in chk:
            print("FAIL 校验：缺少", token)
            return 1
    if "\x00" in chk:
        print("FAIL 校验：含 NUL")
        return 1

    # 备份原件 → 删原 → 落原名
    shutil.copy2(TARGET, BAK)
    os.remove(TARGET)
    shutil.copy2(NEW, TARGET)

    print("\n新文件字节:", len(chk.encode("utf-8")))
    print("备份:", BAK)
    print("落盘:", TARGET)
    print("原始字节:", len(raw))
    return 0


if __name__ == "__main__":
    sys.exit(main())
