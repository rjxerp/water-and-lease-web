# -*- coding: utf-8 -*-
"""统一的 Excel / PDF 导出出口（第三批 · 结构性改善 Task #19）。

## 为什么有这个模块

`water/blueprints/` 下 6 个导出接口此前各自复制了一整套 openpyxl 样板：
Workbook → 标题合并 → 空行 → 表头加粗/填充 → 数据行边框居中 → 列宽 →
`_sanitize_workbook()` → `send_file()`，同一段逻辑重复 6 遍（近 240 行）。
本模块把它收口成一组小函数 + 一个统一出口 `xlsx_response()`。

## 设计红线：零行为变更

抽取的唯一目的是「少写重复代码」，**不是**改导出效果。因此：

* 共享的样式常量（`FONT_BOLD` / `FONT_TITLE` / `BORDER_THIN` / 各填充色）与
  被替换掉的逐接口实现**逐属性等价**；
* `write_header()` 固定追加在当前工作表末尾（`ws.max_row`），与原先
  `ws.append(headers)` 后 `ws[3]` / `ws[1]` 取行完全同义；
* 未显式传 `fill`/`height` 时**不写**该属性，保持单元格为 openpyxl 默认值
  （`PatternFill` 的 patternType 仍为 None、行高仍为默认），避免"顺手美化"；
* `xlsx_response()` 只做「净化下载文件名 → 公式注入防护 → 写内存 → 下发」。

护栏：`_stage3/_dump_excel_shape.py` 把每个导出接口的产出（工作表名 / 合并区域 /
列宽 / 行高 / 每个单元格的值·字体·填充·对齐·边框·数字格式 / 页面设置）导出为 JSON，
改动前后逐字段 diff，必须**完全一致**。
"""
import io

from flask import send_file
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from core.helpers import _safe_filename_part, _sanitize_workbook

XLSX_MIMETYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_MIMETYPE = "application/pdf"

# ---- 共享样式（与原逐接口实现逐属性一致，改这里等于改全部导出） ----
_THIN = Side(style="thin")
BORDER_THIN = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)

ALIGN_CENTER = Alignment(horizontal="center")
ALIGN_CENTER_MID = Alignment(horizontal="center", vertical="center")

FONT_BOLD = Font(bold=True)
FONT_TITLE = Font(bold=True, size=14)

#: 费用 / 收费 / 报表类表头底色（浅蓝）
HEADER_FILL_BLUE = PatternFill("solid", fgColor="DDEBF7")
#: 欠费明细表头底色（浅粉，与原实现一致）
HEADER_FILL_PINK = PatternFill("solid", fgColor="FCE4EC")


def new_sheet(sheet_title):
    """建一个只含单个工作表的工作簿，并命名该表。返回 (wb, ws)。"""
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    return wb, ws


def write_title(ws, caption, last_col, *, font=FONT_TITLE, align=ALIGN_CENTER_MID, height=None):
    """在第 1 行写大标题并横向合并 `A1:<last_col>1`。

    last_col 传列字母（如 "M"）；height 为 None 时不设置行高（部分报表原本就没设）。
    """
    ws.merge_cells("A1:%s1" % last_col)
    ws["A1"] = caption
    ws["A1"].font = font
    ws["A1"].alignment = align
    if height is not None:
        ws.row_dimensions[1].height = height


def write_blank_row(ws):
    """追加一个空行（保持标题与表头之间那一行间距，与旧实现同义）。"""
    ws.append([])


def write_header(ws, headers, *, fill=None, font=FONT_BOLD, align=ALIGN_CENTER_MID):
    """追加表头行并套用样式（加粗 / 居中 / 细边框 / 可选底色）。"""
    ws.append(list(headers))
    for c in ws[ws.max_row]:
        c.font = font
        if fill is not None:
            c.fill = fill
        c.alignment = align
        c.border = BORDER_THIN


def write_rows(ws, rows, *, border=BORDER_THIN, align=ALIGN_CENTER, font=None):
    """逐行追加数据行并套用统一样式。rows 可传生成器。返回最后一行行号。"""
    for values in rows:
        ws.append(list(values))
        for c in ws[ws.max_row]:
            if border is not None:
                c.border = border
            if align is not None:
                c.alignment = align
            if font is not None:
                c.font = font
    return ws.max_row


def write_total_row(ws, values, *, font=FONT_BOLD, border=BORDER_THIN):
    """在数据行之后空一行，再写一行加粗合计（报表口径）。返回该行行号。"""
    ws.append([])
    ws.append(list(values))
    for c in ws[ws.max_row]:
        c.font = font
        if border is not None:
            c.border = border
    return ws.max_row


def set_column_widths(ws, widths, start=1):
    """按列顺序设置固定列宽；widths 为数值列表，start 为起始列序号（默认 A 列）。"""
    from openpyxl.utils import get_column_letter
    for i, w in enumerate(widths, start):
        ws.column_dimensions[get_column_letter(i)].width = w


def autofit_column_widths(ws, *, minimum=10, pad=4, maximum=24, default=8):
    """按列内最长内容估算列宽（报表用）。

    跳过合并单元格（`MergedCell` 的 value 恒为 None，否则会被误当成长度 0），
    结果裁剪到 [minimum, maximum] 区间内。参数取值与旧实现逐项一致。
    """
    from openpyxl.cell.cell import MergedCell
    from openpyxl.utils import get_column_letter
    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col
                       if c.value is not None and not isinstance(c, MergedCell)), default=default)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(max_len + pad, minimum), maximum)


def safe_download_name(name, ext):
    """净化下载文件名：剔除文件系统非法字符、过长截断，并保证扩展名不丢。"""
    stem = name
    if ext and name.lower().endswith(ext.lower()):
        stem = name[:-len(ext)]
    return _safe_filename_part(stem) + ext


def xlsx_response(wb, download_name):
    """Excel 统一出口：公式注入防护 → 写内存 → 以附件下发。"""
    buf = io.BytesIO()
    _sanitize_workbook(wb)
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=safe_download_name(download_name, ".xlsx"),
                     mimetype=XLSX_MIMETYPE)


def pdf_response(buf, download_name):
    """PDF 统一出口：Buf 已在 0 位，直接以附件下发。"""
    return send_file(buf, as_attachment=True,
                     download_name=safe_download_name(download_name, ".pdf"),
                     mimetype=PDF_MIMETYPE)
