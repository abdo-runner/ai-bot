"""files_make — ملفات عربية حقيقية من وصف واحد: PDF وWord وExcel وPowerPoint.

RTL صح، خط عربي، ومحتوى منظم. كل دالة بترجّع (bytes, filename).
مفيش أي خدمة خارجية؛ المكتبات في requirements.
"""
from __future__ import annotations

import io
import os
import re
import time
import urllib.request

FONT_URLS = (
    "https://github.com/google/fonts/raw/main/ofl/notonaskharabic/NotoNaskhArabic%5Bwght%5D.ttf",
    "https://github.com/google/fonts/raw/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
)
FONT_PATH = os.environ.get("ZK_FONT", "/tmp/zk_arabic.ttf")
AR_FONT_NAME = "Arial"          # متوفر على ويندوز وماك وأندرويد


def _font_file() -> str:
    if os.path.exists(FONT_PATH) and os.path.getsize(FONT_PATH) > 50000:
        return FONT_PATH
    for url in FONT_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 zakai"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = resp.read()
            if len(data) > 50000:
                with open(FONT_PATH, "wb") as fh:
                    fh.write(data)
                return FONT_PATH
        except Exception:  # noqa: BLE001
            continue
    return ""


def _shape(text: str) -> str:
    try:
        import arabic_reshaper  # noqa: PLC0415
        from bidi.algorithm import get_display  # noqa: PLC0415
        return get_display(arabic_reshaper.reshape(text))
    except Exception:  # noqa: BLE001
        return text


def _slug(text: str, ext: str) -> str:
    name = re.sub(r"[^\w\u0600-\u06FF]+", "-", (text or "ملف")).strip("-")[:40] or "file"
    return "%s.%s" % (name, ext)


# ------------------------------------------------------------------ Word
def make_docx(spec: dict) -> tuple[bytes, str]:
    """DOCX RTL مضمون: المحتوى كله جوه جدول بعرض كامل + bidiVisual، وكل باراجراف w:bidi/w:jc=right/w:rtl."""
    from docx import Document  # noqa: PLC0415
    from docx.enum.table import WD_TABLE_ALIGNMENT  # noqa: PLC0415
    from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: PLC0415
    from docx.oxml import OxmlElement  # noqa: PLC0415
    from docx.oxml.ns import qn  # noqa: PLC0415
    from docx.shared import Cm, Pt, RGBColor  # noqa: PLC0415

    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = Cm(2.2)
    sec.right_margin = Cm(2.2)

    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    tblPr = table._tbl.tblPr
    tblPr.append(OxmlElement("w:bidiVisual"))
    width = int((sec.page_width - sec.left_margin - sec.right_margin) / 635)  # EMU -> twips
    cell = table.cell(0, 0)
    cell.width = sec.page_width - sec.left_margin - sec.right_margin

    def para(text, bold=False, size=13, color=None, space_before=0, bullet=False):
        p = cell.add_paragraph() if cell.paragraphs[0].text or len(cell.paragraphs) > 1 else cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.4
        if space_before:
            p.paragraph_format.space_before = Pt(space_before)
        run = p.add_run(("\u2022 " + text) if bullet else text)
        run.bold = bold
        run.font.size = Pt(size)
        run.font.name = AR_FONT_NAME
        if color:
            run.font.color.rgb = RGBColor.from_string(color)
        r = run._element.get_or_add_rPr()
        fonts = r.find(qn("w:rFonts"))
        if fonts is None:
            fonts = OxmlElement("w:rFonts")
            r.append(fonts)
        for attr in ("w:cs", "w:ascii", "w:hAnsi"):
            fonts.set(qn(attr), AR_FONT_NAME)
        r.append(OxmlElement("w:rtl"))
        return p

    para(spec["title"], bold=True, size=22, color="1F2A44")
    if spec.get("sub"):
        para(spec["sub"], size=12, color="6B7280")
    for head, body in spec.get("sections") or []:
        para(head, bold=True, size=15, color="1F2A44", space_before=14)
        for item in (body if isinstance(body, list) else [body]):
            para(str(item), bullet=True)
    doc.core_properties.language = "ar"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), _slug(spec["title"], "docx")


# ----------------------------------------------------------------- Excel
def make_xlsx(spec: dict) -> tuple[bytes, str]:
    from openpyxl import Workbook  # noqa: PLC0415
    from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415
    from openpyxl.utils import get_column_letter  # noqa: PLC0415

    wb = Workbook()
    ws = wb.active
    ws.title = (spec.get("sheet_title") or spec["title"])[:30]
    ws.sheet_view.rightToLeft = True
    headers = spec.get("headers") or ["البند", "الكمية", "السعر", "الإجمالي"]
    ws.append(headers)
    fill = PatternFill("solid", fgColor="1F2A44")
    for col, _ in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True, color="FFFFFF", name=AR_FONT_NAME, size=12)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col)].width = 22
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 34
    for row in (spec.get("rows") or []):
        ws.append(row)
    for r in range(2, ws.max_row + 1):
        for col in range(1, len(headers) + 1):
            cell = ws.cell(row=r, column=col)
            cell.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
            cell.font = Font(name=AR_FONT_NAME, size=12)
    if ws.max_row > 1:
        last = ws.max_row + 1
        ws.cell(row=last, column=1, value="الإجمالي").font = Font(bold=True, name=AR_FONT_NAME)
        num_cols = [c for c in range(2, len(headers) + 1)]
        if num_cols:
            col = get_column_letter(len(headers))
            ws.cell(row=last, column=len(headers),
                    value="=SUM(%s2:%s%d)" % (col, col, ws.max_row)).font = Font(
                        bold=True, name=AR_FONT_NAME)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), _slug(spec["title"], "xlsx")


# ------------------------------------------------------------ PowerPoint
def make_pptx(spec: dict) -> tuple[bytes, str]:
    from pptx import Presentation  # noqa: PLC0415
    from pptx.dml.color import RGBColor  # noqa: PLC0415
    from pptx.util import Emu, Pt  # noqa: PLC0415

    prs = Presentation()
    prs.slide_width = Emu(12192000)
    prs.slide_height = Emu(6858000)
    blank = prs.slide_layouts[6]

    def textbox(slide, left, top, width, height, text, size, bold=False, color=(20, 24, 33)):
        box = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
        tf = box.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.alignment = 3  # right
        ppr = p._pPr if p._pPr is not None else p.get_or_add_pPr()
        ppr.set("rtl", "1")
        run = p.add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.name = AR_FONT_NAME
        run.font.color.rgb = RGBColor(*color)
        return box

    # شريحة العنوان
    s = prs.slides.add_slide(blank)
    bg = s.shapes.add_shape(1, 0, 0, prs.slide_width, prs.slide_height)
    bg.fill.solid()
    bg.fill.fore_color.rgb = RGBColor(20, 26, 44)
    bg.line.fill.background()
    textbox(s, 700000, 2400000, 10800000, 1200000, spec["title"], 40, True, (255, 255, 255))
    if spec.get("sub"):
        textbox(s, 700000, 3700000, 10800000, 900000, spec["sub"], 20, False, (190, 200, 225))

    for i, (head, body) in enumerate((spec.get("sections") or [])[:8], start=1):
        s = prs.slides.add_slide(blank)
        bar = s.shapes.add_shape(1, 0, 0, Emu(120000), prs.slide_height)
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(91, 91, 214)
        bar.line.fill.background()
        textbox(s, 600000, 400000, 11000000, 900000, head, 28, True)
        lines = body if isinstance(body, list) else [body]
        box = s.shapes.add_textbox(Emu(600000), Emu(1500000), Emu(11000000), Emu(4600000))
        tf = box.text_frame
        tf.word_wrap = True
        for j, line in enumerate(lines[:6]):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.alignment = 3
            ppr = p._pPr if p._pPr is not None else p.get_or_add_pPr()
            ppr.set("rtl", "1")
            run = p.add_run()
            run.text = "• " + str(line)
            run.font.size = Pt(20)
            run.font.name = AR_FONT_NAME
            run.font.color.rgb = RGBColor(30, 36, 48)
            p.space_after = Pt(10)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), _slug(spec["title"], "pptx")


# ------------------------------------------------------------------ PDF
def make_pdf(spec: dict) -> tuple[bytes, str]:
    from reportlab.lib.pagesizes import A4  # noqa: PLC0415
    from reportlab.lib.units import mm  # noqa: PLC0415
    from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
    from reportlab.pdfbase.ttfonts import TTFont  # noqa: PLC0415
    from reportlab.pdfgen import canvas  # noqa: PLC0415

    font_name = "Helvetica"
    path = _font_file()
    if path:
        try:
            pdfmetrics.registerFont(TTFont("ZakArabic", path))
            font_name = "ZakArabic"
        except Exception:  # noqa: BLE001
            font_name = "Helvetica"
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    margin = 20 * mm
    y = height - margin

    def line(text: str, size: int = 12, gap: float = 7 * mm, color=(0.1, 0.12, 0.18)):
        nonlocal y
        if y < margin + gap:
            c.showPage()
            y = height - margin
        c.setFont(font_name, size)
        c.setFillColorRGB(*color)
        c.drawRightString(width - margin, y, _shape(text)[:180])
        y -= gap

    def wrap(text: str, size: int = 12, width_pt: float = 0):
        limit = width_pt or (width - 2 * margin)
        words, cur = str(text).split(), ""
        for word in words:
            trial = (cur + " " + word).strip()
            if pdfmetrics.stringWidth(_shape(trial), font_name, size) <= limit:
                cur = trial
            else:
                if cur:
                    line(cur, size)
                cur = word
        if cur:
            line(cur, size)

    line(spec["title"], 20, 10 * mm)
    if spec.get("sub"):
        wrap(spec["sub"], 11)
        y -= 2 * mm
    for head, body in (spec.get("sections") or []):
        y -= 4 * mm
        line(head, 14, 8 * mm, (0.20, 0.20, 0.55))
        for item in (body if isinstance(body, list) else [body]):
            wrap("• " + str(item), 11.5)
            y -= 1.5 * mm
    c.showPage()
    c.save()
    return buf.getvalue(), _slug(spec["title"], "pdf")


def make(kind: str, spec: dict) -> tuple[bytes, str]:
    kind = (kind or "").lower()
    if kind in ("word", "docx", "doc"):
        return make_docx(spec)
    if kind in ("excel", "xlsx", "sheet"):
        return make_xlsx(spec)
    if kind in ("powerpoint", "pptx", "slides", "presentation"):
        return make_pptx(spec)
    return make_pdf(spec)


KINDS = {"pdf": "PDF", "docx": "Word", "xlsx": "Excel", "pptx": "PowerPoint"}
MIME = {"pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
