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


def _wrap(text: str, font: str, size: float, width_pt: float) -> list:
    """تقسيم النص لعرض الصفحة بالقياس الحقيقي للخط."""
    try:
        from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return [str(text)]
    out, cur = [], ""
    for word in str(text).split():
        trial = (cur + " " + word).strip()
        try:
            w = pdfmetrics.stringWidth(_shape(trial), font, size)
        except Exception:  # noqa: BLE001
            w = len(trial) * size * 0.5
        if w <= width_pt or not cur:
            cur = trial
        else:
            out.append(cur)
            cur = word
    if cur:
        out.append(cur)
    return out or [""]


def _slug(text: str, ext: str) -> str:
    head = re.split(r"[،,.]|\s-\s|—", (text or "").strip())[0]
    head = re.sub(r"^(موقع|تطبيق|خطة|تقرير)\s+(لـ|ل|عن)?\s*", "", head).strip()
    name = re.sub(r"[^\w\u0600-\u06FF]+", "-", head or "ملف").strip("-")[:32] or "ملف"
    return "%s.%s" % (name, ext)




# ------------------------------------------------------- محتوى المستند
_CATS = {
    "fashion": {
        "words": ("ملابس", "فساتين", "أزياء", "موضة", "بوتيك", "محل"),
        "what": "محل ملابس نسائية",
        "audience": ["بنات وسيدات من ٢٠ لـ ٤٠ سنة في {city} والمناطق القريبة",
                     "اللي بتشتري أونلاين وتتابع صفحات الموضة على إنستجرام وتيك توك",
                     "عميلات المناسبات: خطوبة، سواريه، وأعياد"],
        "offer": ["تشكيلة متجددة كل أسبوع بأسعار من {low} لـ {high} جنيه",
                  "توصيل لكل المحافظات ودفع عند الاستلام",
                  "خصم ١٠٪ على أول طلب للعميلات الجديدات"],
        "channels": ["إنستجرام: ٣ بوستات أسبوعيًا + ستوري يومي بالمتوفر",
                     "تيك توك: فيديو تجربة القطعة مرة كل أسبوع",
                     "واتساب: قائمة أسعار شهرية لكل العميلات المسجلات",
                     "تسويق بالعمولة: ١٠٪ لكل عميلة بتجيب عميلة جديدة"],
        "budget": [("تصوير التشكيلة", 900), ("إعلانات إنستجرام", 1500),
                   ("تغليف وتوصيل", 700), ("خصومات وترويج", 600), ("احتياطي", 500)],
        "timeline": [("الأسبوع ١", "تصوير ١٠ قطع وتجهيز الحساب والقائمة"),
                     ("الأسبوع ٢", "إطلاق العرض الافتتاحي وجمع أول ٥٠ عميلة"),
                     ("الأسبوع ٣", "أول حملة إعلانية + متابعة الرسائل"),
                     ("الأسبوع ٤", "قياس المبيعات وتعديل الأسعار والتشكيلة")],
        "kpis": [("١٠٠", "عميلة جديدة"), ("٢٥٪", "تكرار شراء"),
                 ("٣٠", "طلب شهريًا"), ("٤٨ س", "زمن الرد")],
        "slides": [("الفرصة", ["سوق الملابس النسائية في {city} بيتحرك أونلاين",
                               "العميلة بتشتري من صفحة بتثق فيها وسعرها واضح"]),
                   ("العميلة المستهدفة", ["٢٠–٤٠ سنة، موبايل أولًا",
                                          "بتدور على سعر واضح وتوصيل سريع"]),
                   ("الأسعار", ["من {low} لـ {high} جنيه", "خصم ١٠٪ على أول طلب"]),
                   ("الميزانية الشهرية", ["تصوير ٩٠٠ · إعلانات ١٥٠٠",
                                          "تغليف ٧٠٠ · خصومات ٦٠٠ · احتياطي ٥٠٠"]),
                   ("الجدول الزمني", ["٤ أسابيع: تصوير → إطلاق → إعلانات → قياس"]),
                   ("مؤشرات النجاح", ["١٠٠ عميلة · ٢٥٪ تكرار · ٣٠ طلب شهريًا"])],
    },
    "clinic": {
        "words": ("عيادة", "أسنان", "طبيب", "دكتور", "clinic", "dental"),
        "what": "عيادة أسنان",
        "audience": ["سكان {city} من ٢٥ لـ ٤٥ سنة", "أسر بتدور على مواعيد بعد الشغل",
                     "مرضى تجميل الأسنان والتنظيف الدوري"],
        "offer": ["كشف بـ {low} جنيه شامل الخطة العلاجية",
                  "مواعيد مسائية لحد ٩ بالليل",
                  "متابعة على واتساب بعد الزيارة"],
        "channels": ["خرائط جوجل: تحديث الملف والصور والتقييمات",
                     "إنستجرام: نتائج قبل/بعد بموافقة المريض",
                     "واتساب: تأكيد وتذكير المواعيد",
                     "تعاون مع صيدليات ومناطق سكنية قريبة"],
        "budget": [("إعلانات محلية", 1200), ("تصوير العيادة", 500),
                   ("طباعة كروت وبروشور", 400), ("خصومات كشف", 400), ("احتياطي", 500)],
        "timeline": [("الأسبوع ١", "تحديث ملف جوجل وتصوير العيادة"),
                     ("الأسبوع ٢", "تشغيل حملة إعلانات محلية ٥ كم"),
                     ("الأسبوع ٣", "تذكير المواعيد ومتابعة التقييمات"),
                     ("الأسبوع ٤", "قياس نسبة الحضور وتقليل الغياب")],
        "kpis": [("٤٠", "حجز شهريًا"), ("٩٠٪", "حضور المواعيد"),
                 ("٤.٨", "تقييم جوجل"), ("٢٤ س", "زمن الرد")],
        "slides": [("الفرصة", ["الطلب على عيادات الأسنان في {city} بيزيد",
                               "المريض بيحجز من الموبايل لو اللينك سهل"]),
                   ("المريض المستهدف", ["٢٥–٤٥ سنة، أسرة، مواعيد مسائية"]),
                   ("الخدمات والأسعار", ["كشف {low} جنيه", "تنظيف وحشو تجميلي"]),
                   ("الميزانية الشهرية", ["إعلانات ١٢٠٠ · تصوير ٥٠٠",
                                          "طباعة ٤٠٠ · خصومات ٤٠٠ · احتياطي ٥٠٠"]),
                   ("الجدول الزمني", ["٤ أسابيع: ملف جوجل → إعلانات → تذكير → قياس"]),
                   ("مؤشرات النجاح", ["٤٠ حجز · ٩٠٪ حضور · تقييم ٤.٨"])],
    },
    "food": {
        "words": ("مطعم", "مشويات", "كافيه", "أكل", "طعام", "حلويات", "مخبز"),
        "what": "مطعم",
        "audience": ["سكان {city} والدواير القريبة", "طلبات الغدا والعشا والتجمعات",
                     "اللي بيطلب دليفري من تطبيقات الأكل"],
        "offer": ["أطباق من {low} لـ {high} جنيه", "توصيل لكل المحافظات",
                  "عرض عائلي كل خميس"],
        "channels": ["تطبيقات الدليفري + لينك طلب مباشر", "إنستجرام: صور الأطباق والعروض",
                     "واتساب: طلبات مباشرة بدون عمولة", "تقييمات جوجل"],
        "budget": [("تصوير الأطباق", 700), ("إعلانات محلية", 1300),
                   ("تغليف", 600), ("خصومات", 500), ("احتياطي", 400)],
        "timeline": [("الأسبوع ١", "تصوير الأطباق وتحديث المنيو"), ("الأسبوع ٢", "إطلاق عرض العيلة"),
                     ("الأسبوع ٣", "حملة إعلانات ٥ كم"), ("الأسبوع ٤", "قياس التكرار والمرتجعات")],
        "kpis": [("١٥٠", "طلب شهريًا"), ("٣٥٪", "طلب متكرر"), ("٤.٧", "تقييم"), ("٣٥ د", "زمن التوصيل")],
        "slides": [("الفرصة", ["سوق الأكل في {city} بيكبر أونلاين",
                               "الصورة والسعر هما قرار الطلب"]),
                   ("العميل المستهدف", ["عائلات وشباب، طلب مسائي"]),
                   ("الأسعار", ["من {low} لـ {high} جنيه"]),
                   ("الميزانية الشهرية", ["تصوير ٧٠٠ · إعلانات ١٣٠٠ · تغليف ٦٠٠"]),
                   ("الجدول الزمني", ["٤ أسابيع: تصوير → عرض → إعلان → قياس"]),
                   ("مؤشرات النجاح", ["١٥٠ طلب · ٣٥٪ تكرار · ٤.٧ تقييم"])],
    },
    "generic": {
        "words": (),
        "what": "النشاط",
        "audience": ["العملاء في {city} والمناطق القريبة",
                     "اللي بيدور على خدمة واضحة وسعر معروف",
                     "العملاء اللي بيرجعوا بعد أول تجربة"],
        "offer": ["عرض واضح وسعر معلن من البداية",
                  "تواصل سريع على واتساب والرد في نفس اليوم",
                  "متابعة بعد التسليم"],
        "channels": ["إنستجرام وفيسبوك: محتوى أسبوعي", "واتساب: قائمة الأسعار والطلبات",
                     "جوجل: ملف النشاط والتقييمات", "توصيات العملاء الحاليين"],
        "budget": [("إعلانات", 1400), ("تصوير ومحتوى", 800), ("طباعة", 400),
                   ("خصومات", 500), ("احتياطي", 400)],
        "timeline": [("الأسبوع ١", "تجهيز المحتوى والأسعار"), ("الأسبوع ٢", "إطلاق العرض"),
                     ("الأسبوع ٣", "حملة إعلانية"), ("الأسبوع ٤", "قياس النتائج")],
        "kpis": [("٨٠", "عميل جديد"), ("٢٥٪", "تكرار"), ("٤٨ س", "زمن الرد"), ("٤.٥", "تقييم")],
        "slides": [("الفرصة", ["الطلب موجود في {city} والسوق بيتحرك أونلاين"]),
                   ("العميل المستهدف", ["عميل محلي بيدور على سعر واضح"]),
                   ("العرض", ["عرض واضح ومتابعة"]),
                   ("الميزانية الشهرية", ["إعلانات ١٤٠٠ · تصوير ٨٠٠ · طباعة ٤٠٠"]),
                   ("الجدول الزمني", ["٤ أسابيع: تجهيز → إطلاق → إعلان → قياس"]),
                   ("مؤشرات النجاح", ["٨٠ عميل · ٢٥٪ تكرار · ٤.٥ تقييم"])],
    },
}


def _cat(topic: str) -> dict:
    low = (topic or "").lower()
    for key in ("fashion", "clinic", "food"):
        if any(w in low for w in _CATS[key]["words"]):
            return _CATS[key]
    return _CATS["generic"]


def _nums(topic: str) -> list:
    out = []
    for n in re.findall(r"[\d\u0660-\u0669]{2,}", topic or ""):
        try:
            out.append(int(n.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))))
        except Exception:  # noqa: BLE001
            pass
    return sorted({n for n in out if 20 <= n <= 500000})


def _ar(n) -> str:
    return str(n).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))


def build_plan(topic: str, title: str = "") -> dict:
    """خطة كاملة من وصف قصير: ٦ أقسام + ميزانية + جدول زمني + مؤشرات."""
    cat = _cat(topic)
    nums = _nums(topic)
    low = nums[0] if nums else 500
    high = nums[-1] if len(nums) > 1 else int(low * 2)
    city = "القاهرة"
    for c in ("القاهرة", "الجيزة", "الإسكندرية", "اسكندرية", "المنصورة", "طنطا", "أسيوط", "المعادي"):
        if c in (topic or ""):
            city = c
            break
    fill = lambda t: t.format(city=city, low=_ar(low), high=_ar(high))  # noqa: E731
    name = title or re.sub(r"^(موقع|تطبيق|خطة|تقرير)\s+(لـ|ل|عن)?\s*", "", topic or "").strip()[:60] or "خطة"
    budget_rows = [(b, v, "%s٪" % _ar(round(v * 100 / max(1, sum(x[1] for x in cat["budget"])))))
                   for b, v in cat["budget"]]
    total = sum(x[1] for x in cat["budget"])
    sections = [
        ("الفكرة", [("نشاط %s في %s. الخطة بتحوّل الطلب اليومي لشغل منظم: عرض واضح، سعر معلن، "
                     "وقنوات تواصل قريبة من العميل." % (cat["what"], city)),
                    "الهدف من الخطة: زيادة الطلبات الشهرية مع الحفاظ على هامش ربح معقول."]),
        ("الجمهور المستهدف", [fill(x) for x in cat["audience"]]),
        ("العرض والأسعار", [fill(x) for x in cat["offer"]] +
         ["نطاق السعر الحالي: من %s لـ %s جنيه." % (_ar(low), _ar(high))]),
        ("القنوات والترويج", [fill(x) for x in cat["channels"]]),
        ("الميزانية التقديرية", ["الميزانية الشهرية المقترحة %s جنيه، موزعة كالتالي:" % _ar(total)]),
        ("الجدول الزمني", [("%s — %s" % (w, t)) for w, t in cat["timeline"]]),
        ("مؤشرات النجاح", ["%s %s" % (v, k) for v, k in cat["kpis"]] +
         ["مراجعة الأرقام كل أسبوع وتعديل اللي مش شغال."]),
    ]
    return {
        "title": name, "sub": "خطة تنفيذية شهرية — %s" % city,
        "sections": sections,
        "budget": {"headers": ["البند", "المبلغ (جنيه)", "النسبة"],
                   "rows": [[b, _ar(v), p] for b, v, p in budget_rows],
                   "total": ["الإجمالي", _ar(total), "١٠٠٪"]},
        "slides": [(h, [fill(x) for x in lines]) for h, lines in cat["slides"]],
        "kpis": cat["kpis"], "low": low, "high": high, "city": city,
    }

# ------------------------------------------------------------------ Word
def make_docx(spec: dict) -> tuple[bytes, str]:
    """مستند RTL كامل: عنوان + ٦ أقسام + جدول ميزانية. w:jc=right + w:rtl على الرن."""
    from docx import Document  # noqa: PLC0415
    from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: PLC0415
    from docx.oxml import OxmlElement  # noqa: PLC0415
    from docx.oxml.ns import qn  # noqa: PLC0415
    from docx.shared import Pt, RGBColor  # noqa: PLC0415

    plan = spec if spec.get("sections") else build_plan(spec.get("topic") or spec.get("title", ""),
                                                        spec.get("title", ""))
    doc = Document()

    def para(text, bold=False, size=12, color=None, space_before=0, bullet=False):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        if space_before:
            p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.45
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

    para(plan["title"], bold=True, size=24, color="6B2A6B")
    if plan.get("sub"):
        para(plan["sub"], size=12, color="6B7280")
    para(_ar(time.strftime("%d/%m/%Y")), size=10, color="6B7280")

    for head, body in plan["sections"]:
        para(head, bold=True, size=15, color="6B2A6B", space_before=16)
        for item in (body if isinstance(body, list) else [body]):
            para(str(item), bullet=True, size=11.5)
        if head.startswith("الميزانية") and plan.get("budget"):
            b = plan["budget"]
            rows = [b["headers"]] + b["rows"] + [b["total"]]
            t = doc.add_table(rows=len(rows), cols=len(b["headers"]))
            t.style = "Table Grid"
            t.alignment = 2  # right
            t._tbl.tblPr.append(OxmlElement("w:bidiVisual"))
            for ri, row in enumerate(rows):
                for ci, cell in enumerate(row):
                    c = t.cell(ri, ci)
                    c.text = ""
                    pp = c.paragraphs[0]
                    pp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                    run = pp.add_run(str(cell))
                    run.font.size = Pt(11)
                    run.font.name = AR_FONT_NAME
                    run.bold = ri == 0 or ri == len(rows) - 1
                    run._element.get_or_add_rPr().append(OxmlElement("w:rtl"))
    doc.core_properties.language = "ar"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), _slug(plan["title"], "docx")


# ----------------------------------------------------------------- Excel
def make_xlsx(spec: dict) -> tuple[bytes, str]:
    from openpyxl import Workbook  # noqa: PLC0415
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # noqa: PLC0415
    from openpyxl.utils import get_column_letter  # noqa: PLC0415

    plan = spec if spec.get("budget") else build_plan(spec.get("topic") or spec.get("title", ""),
                                                      spec.get("title", ""))
    b = plan["budget"]
    headers = spec.get("headers") or b["headers"]
    rows = spec.get("rows") or b["rows"]
    wb = Workbook()
    ws = wb.active
    ws.title = (spec.get("sheet_title") or plan["title"])[:28]
    ws.sheet_view.rightToLeft = True
    ncol = len(headers)
    ACC = "6B2A6B"

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    t = ws.cell(row=1, column=1, value=plan["title"])
    t.font = Font(bold=True, size=12, name=AR_FONT_NAME, color="FFFFFF")
    t.fill = PatternFill("solid", fgColor=ACC)
    t.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 52

    sub = ws.cell(row=2, column=1, value="%s — %s" % (plan.get("sub") or "", _ar(time.strftime("%d/%m/%Y"))))
    sub.font = Font(size=10, name=AR_FONT_NAME, color="555B6B")
    sub.alignment = Alignment(horizontal="right", vertical="center", wrap_text=False)
    ws.row_dimensions[2].height = 22

    hr = 4
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=hr, column=i, value=h)
        c.font = Font(bold=True, color="FFFFFF", name=AR_FONT_NAME, size=11)
        c.fill = PatternFill("solid", fgColor="1F2A44")
        c.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
    ws.row_dimensions[hr].height = 30

    thin = Side(style="thin", color="D8DCE6")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    first = hr + 1
    money_total = 0
    for ri, row in enumerate(rows):
        r = first + ri
        for ci, val in enumerate(row, start=1):
            txt = str(val)
            if ci == 2:
                try:
                    money_total += int(txt.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")).replace(",", ""))
                except Exception:  # noqa: BLE001
                    pass
            c = ws.cell(row=r, column=ci, value=txt)
            c.font = Font(name=AR_FONT_NAME, size=11)
            c.alignment = Alignment(horizontal="right", vertical="center")
            c.border = border
            c.number_format = "@"
            if ri % 2 == 1:
                c.fill = PatternFill("solid", fgColor="F7F4F8")

    total_row = first + len(rows)
    total_vals = ["الإجمالي", _ar(money_total), "١٠٠٪"]
    for ci in range(1, ncol + 1):
        c = ws.cell(row=total_row, column=ci,
                    value=total_vals[ci - 1] if ci <= len(total_vals) else "")
        c.font = Font(bold=True, name=AR_FONT_NAME, size=11, color=ACC)
        c.alignment = Alignment(horizontal="right", vertical="center")
        c.fill = PatternFill("solid", fgColor="EFE6F0")
        c.border = border
        c.number_format = "@"
    ws.row_dimensions[total_row].height = 24
    for ci in range(1, ncol + 1):
        ws.column_dimensions[get_column_letter(ci)].width = 28 if ci == 1 else 18
    ws.freeze_panes = "A%d" % first
    try:
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    except Exception:  # noqa: BLE001
        pass
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), _slug(plan["title"], "xlsx")


# ------------------------------------------------------------ PowerPoint
def make_pptx(spec: dict) -> tuple[bytes, str]:
    from pptx import Presentation  # noqa: PLC0415
    from pptx.dml.color import RGBColor  # noqa: PLC0415
    from pptx.util import Emu, Pt  # noqa: PLC0415

    plan = spec if spec.get("slides") else build_plan(spec.get("topic") or spec.get("title", ""),
                                                      spec.get("title", ""))
    prs = Presentation()
    prs.slide_width = Emu(12192000)
    prs.slide_height = Emu(6858000)
    blank = prs.slide_layouts[6]
    ACC = RGBColor(0x6B, 0x2A, 0x6B)
    DARK = RGBColor(0x1B, 0x1F, 0x2E)
    GREY = RGBColor(0x6B, 0x72, 0x80)

    def box(slide, left, top, width, height):
        tb = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
        tb.text_frame.word_wrap = True
        return tb.text_frame

    def put(tf, text, size, bold=False, color=DARK, first=False, space=8):
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        p.alignment = 3
        ppr = p._pPr if p._pPr is not None else p.get_or_add_pPr()
        ppr.set("rtl", "1")
        run = p.add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.name = AR_FONT_NAME
        run.font.color.rgb = color
        p.space_after = Pt(space)
        return p

    def rect(slide, left, top, width, height, color):
        sh = slide.shapes.add_shape(1, Emu(left), Emu(top), Emu(width), Emu(height))
        sh.fill.solid()
        sh.fill.fore_color.rgb = color
        sh.line.fill.background()
        return sh

    # 1) غلاف
    s1 = prs.slides.add_slide(blank)
    rect(s1, 0, 0, prs.slide_width, prs.slide_height, DARK)
    rect(s1, 0, 0, 160000, prs.slide_height, ACC)
    tf = box(s1, 900000, 2200000, 10300000, 2400000)
    put(tf, plan["title"], 34, True, RGBColor(0xFF, 0xFF, 0xFF), first=True, space=14)
    put(tf, plan.get("sub") or "", 18, False, RGBColor(0xC9, 0xCE, 0xE0))
    put(tf, _ar(time.strftime("%d/%m/%Y")), 13, False, RGBColor(0x9A, 0xA2, 0xB8))

    # 2..n) سلايدات المحتوى
    for head, lines in plan["slides"]:
        sl = prs.slides.add_slide(blank)
        rect(sl, 0, 0, prs.slide_width, 150000, ACC)
        tf = box(sl, 800000, 500000, 10600000, 900000)
        put(tf, head, 30, True, ACC, first=True)
        body = box(sl, 800000, 1600000, 10600000, 4400000)
        for j, line in enumerate(lines):
            put(body, "• " + str(line), 20, False, DARK, first=(j == 0), space=12)

    # سلايد الأرقام
    sl = prs.slides.add_slide(blank)
    rect(sl, 0, 0, prs.slide_width, 150000, ACC)
    tf = box(sl, 800000, 500000, 10600000, 800000)
    put(tf, "مؤشرات النجاح", 30, True, ACC, first=True)
    kpis = plan.get("kpis") or []
    n = max(1, len(kpis))
    cw = int(10600000 / n)
    for i, (val, label) in enumerate(kpis):
        left = 800000 + (n - 1 - i) * cw
        rect(sl, left + 60000, 1900000, cw - 180000, 2200000, RGBColor(0xF4, 0xEF, 0xF5))
        t2 = box(sl, left + 60000, 2200000, cw - 180000, 1600000)
        put(t2, str(val), 40, True, ACC, first=True, space=6)
        put(t2, str(label), 15, False, GREY)

    # سلايد الميزانية
    if plan.get("budget"):
        sl = prs.slides.add_slide(blank)
        rect(sl, 0, 0, prs.slide_width, 150000, ACC)
        tf = box(sl, 800000, 500000, 10600000, 800000)
        put(tf, "الميزانية التقديرية", 30, True, ACC, first=True)
        rows = [plan["budget"]["headers"]] + plan["budget"]["rows"] + [plan["budget"]["total"]]
        bt = box(sl, 800000, 1500000, 10600000, 4600000)
        for j, row in enumerate(rows):
            last = j == len(rows) - 1
            put(bt, "  ·  ".join(str(x) for x in row), 18, bold=(j == 0 or last),
                color=(ACC if last else DARK), first=(j == 0), space=10)

    # سلايد ختام
    sl = prs.slides.add_slide(blank)
    rect(sl, 0, 0, prs.slide_width, prs.slide_height, DARK)
    tf = box(sl, 900000, 2500000, 10300000, 1800000)
    put(tf, "الخطوة الجاية", 32, True, RGBColor(0xFF, 0xFF, 0xFF), first=True, space=12)
    put(tf, "تنفيذ الأسبوع الأول ومراجعة الأرقام كل أسبوع.", 18, False,
        RGBColor(0xC9, 0xCE, 0xE0))
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), _slug(plan["title"], "pptx")


# ------------------------------------------------------------------ PDF
def make_pdf(spec: dict) -> tuple[bytes, str]:
    from reportlab.lib.pagesizes import A4  # noqa: PLC0415
    from reportlab.lib.units import mm  # noqa: PLC0415
    from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
    from reportlab.pdfbase.ttfonts import TTFont  # noqa: PLC0415
    from reportlab.pdfgen import canvas  # noqa: PLC0415

    plan = spec if spec.get("sections") else build_plan(spec.get("topic") or spec.get("title", ""),
                                                         spec.get("title", ""))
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
    W, H = A4
    margin = 18 * mm
    ACC = (0.36, 0.16, 0.42)
    INK = (0.08, 0.09, 0.14)
    MUT = (0.42, 0.45, 0.52)

    # ---------- صفحة الغلاف
    c.setFillColorRGB(*ACC)
    c.rect(0, H - 95 * mm, W, 95 * mm, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setFont(font_name, 11)
    c.drawRightString(W - margin, H - 26 * mm, _shape("خطة تنفيذية"))
    c.setFont(font_name, 25)
    title = plan["title"]
    ty = H - 48 * mm
    for chunk in _wrap(title, font_name, 25, W - 2 * margin)[:3]:
        c.drawRightString(W - margin, ty, _shape(chunk))
        ty -= 11 * mm
    c.setFont(font_name, 13)
    c.setFillColorRGB(0.93, 0.9, 0.95)
    c.drawRightString(W - margin, ty - 2 * mm, _shape(plan.get("sub") or ""))
    c.setFillColorRGB(*MUT)
    c.setFont(font_name, 11)
    c.drawRightString(W - margin, H - 118 * mm, _shape(_ar(time.strftime("%d/%m/%Y"))))
    c.drawRightString(W - margin, H - 126 * mm, _shape(plan.get("city") or ""))
    c.setStrokeColorRGB(0.85, 0.85, 0.9)
    c.line(margin, H - 140 * mm, W - margin, H - 140 * mm)
    c.setFont(font_name, 10)
    c.drawRightString(W - margin, H - 148 * mm, _shape("محتوى الخطة: ٧ أقسام · ميزانية · جدول زمني · مؤشرات نجاح"))
    c.showPage()

    # ---------- المحتوى
    y = H - margin
    page_no = 2

    def footer():
        c.setFillColorRGB(*MUT)
        c.setFont(font_name, 9)
        c.drawCentredString(W / 2, 12 * mm, _shape(_ar(page_no)))

    def need(h):
        nonlocal y
        if y < margin + h:
            footer()
            c.showPage()
            y = H - margin

    def heading(text):
        nonlocal y
        need(22 * mm)
        c.setFillColorRGB(*ACC)
        c.rect(W - margin - 3 * mm, y - 1.2 * mm, 3 * mm, 6.4 * mm, stroke=0, fill=1)
        c.setFillColorRGB(*ACC)
        c.setFont(font_name, 15)
        c.drawRightString(W - margin - 6 * mm, y, _shape(text))
        y -= 9 * mm

    def para(text, size=11.5, bullet=True, color=INK):
        nonlocal y
        for chunk in _wrap(text, font_name, size, W - 2 * margin - 6 * mm):
            need(7 * mm)
            c.setFillColorRGB(*color)
            c.setFont(font_name, size)
            c.drawRightString(W - margin, y, _shape(("• " if bullet else "") + chunk))
            y -= 6.4 * mm
        y -= 1.6 * mm

    def table(spec_t):
        nonlocal y
        headers, rows, total = spec_t["headers"], spec_t["rows"], spec_t.get("total")
        col_w = [(W - 2 * margin) * x for x in (0.45, 0.3, 0.25)]
        row_h = 9 * mm
        need(row_h * (len(rows) + 2) + 6 * mm)
        x_right = W - margin
        c.setFillColorRGB(*ACC)
        c.rect(margin, y - row_h + 2.4 * mm, W - 2 * margin, row_h, stroke=0, fill=1)
        cx = x_right
        c.setFillColorRGB(1, 1, 1)
        c.setFont(font_name, 10.5)
        for i, hcell in enumerate(headers):
            c.drawRightString(cx - 3 * mm, y - 3.6 * mm, _shape(str(hcell)))
            cx -= col_w[i]
        y -= row_h
        for r, row in enumerate(rows):
            if r % 2 == 0:
                c.setFillColorRGB(0.965, 0.955, 0.975)
                c.rect(margin, y - row_h + 2.4 * mm, W - 2 * margin, row_h, stroke=0, fill=1)
            cx = x_right
            c.setFillColorRGB(*INK)
            c.setFont(font_name, 10.5)
            for i, cell in enumerate(row):
                c.drawRightString(cx - 3 * mm, y - 3.6 * mm, _shape(str(cell)))
                cx -= col_w[i]
            y -= row_h
        if total:
            c.setFillColorRGB(0.92, 0.88, 0.94)
            c.rect(margin, y - row_h + 2.4 * mm, W - 2 * margin, row_h, stroke=0, fill=1)
            cx = x_right
            c.setFillColorRGB(*ACC)
            c.setFont(font_name, 11)
            for i, cell in enumerate(total):
                c.drawRightString(cx - 3 * mm, y - 3.6 * mm, _shape(str(cell)))
                cx -= col_w[i]
            y -= row_h
        y -= 4 * mm

    for head, body in plan["sections"]:
        heading(head)
        if head.startswith("الميزانية") and plan.get("budget"):
            for line in body:
                para(line)
            table(plan["budget"])
        else:
            for item in (body if isinstance(body, list) else [body]):
                para(str(item))
        y -= 2 * mm
    footer()
    c.showPage()
    c.save()
    return buf.getvalue(), _slug(plan["title"], "pdf")



# ------------------------------------------------------------ نصوص وكود
def _plan_or_build(spec: dict) -> dict:
    return spec if spec.get("sections") else build_plan(spec.get("topic") or spec.get("title", ""),
                                                         spec.get("title", ""))


def make_txt(spec: dict) -> tuple[bytes, str]:
    plan = _plan_or_build(spec)
    lines = [plan["title"], plan.get("sub") or "", "=" * 46, ""]
    for head, body in plan["sections"]:
        lines.append("## " + head)
        for item in (body if isinstance(body, list) else [body]):
            lines.append("  • " + str(item))
        if head.startswith("الميزانية") and plan.get("budget"):
            b = plan["budget"]
            lines.append("  " + " | ".join(str(x) for x in b["headers"]))
            for row in b["rows"] + [b["total"]]:
                lines.append("  " + " | ".join(str(x) for x in row))
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8-sig"), _slug(plan["title"], "txt")


def make_csv(spec: dict) -> tuple[bytes, str]:
    plan = _plan_or_build(spec)
    b = plan.get("budget") or {"headers": ["البند", "المبلغ"], "rows": [], "total": None}
    rows = [b["headers"]] + [[str(c) for c in r] for r in b["rows"]]
    if b.get("total"):
        rows.append([str(c) for c in b["total"]])
    out = []
    for row in rows:
        out.append(",".join('"%s"' % str(c).replace('"', '""') for c in row))
    return ("\r\n".join(out) + "\r\n").encode("utf-8-sig"), _slug(plan["title"], "csv")


def make_html_doc(spec: dict) -> tuple[bytes, str]:
    plan = _plan_or_build(spec)
    esc = __import__("html").escape
    parts = []
    for head, body in plan["sections"]:
        items = "".join("<li>%s</li>" % esc(str(x)) for x in (body if isinstance(body, list) else [body]))
        table = ""
        if head.startswith("الميزانية") and plan.get("budget"):
            b = plan["budget"]
            rows = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % esc(str(c)) for c in r)
                           for r in b["rows"] + [b["total"]])
            table = ("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>"
                     % ("".join("<th>%s</th>" % esc(str(h)) for h in b["headers"]), rows))
        parts.append("<section><h2>%s</h2><ul>%s</ul>%s</section>" % (esc(head), items, table))
    html_doc = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>%s</title>
<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;900&display=swap" rel="stylesheet">
<style>body{font-family:'Cairo',Tahoma,Arial,sans-serif;background:#f7f4f8;color:#141821;margin:0;padding:28px 14px;line-height:1.9}
.doc{max-width:820px;margin:0 auto;background:#fff;border-radius:14px;padding:34px 30px;box-shadow:0 8px 30px rgba(20,24,33,.08)}
h1{font-size:26px;margin:0 0 4px;color:#6B2A6B}.sub{color:#6b7280;margin:0 0 22px}
h2{font-size:18px;color:#6B2A6B;margin:24px 0 8px;border-top:1px solid #eee;padding-top:14px}
ul{margin:0;padding-right:18px}li{margin:4px 0}
table{width:100%%;border-collapse:collapse;margin-top:10px;font-size:14px}
th,td{border:1px solid #e6e2ea;padding:8px;text-align:right}th{background:#6B2A6B;color:#fff}
tr:last-child td{font-weight:800;background:#f3ecf4}</style></head><body><div class="doc">
<h1>%s</h1><p class="sub">%s</p>%s</div></body></html>""" % (
        esc(plan["title"]), esc(plan["title"]), esc(plan.get("sub") or ""), "".join(parts))
    return html_doc.encode("utf-8"), _slug(plan["title"], "html")


_PY_TEMPLATES = {
    "sales": ('''#!/usr/bin/env python3
"""تقرير مبيعات يومي — بيانات تجريبية جاهزة، عدّلها أو اقراها من CSV."""
from __future__ import annotations

import csv
import sys
from pathlib import Path


def load(path: str | None) -> list[dict]:
    if path and Path(path).exists():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            return [{"day": r["اليوم"], "amount": float(r["المبلغ"])} for r in csv.DictReader(fh)]
    return [{"day": "السبت", "amount": 1200}, {"day": "الأحد", "amount": 950},
            {"day": "الاثنين", "amount": 1600}, {"day": "الثلاثاء", "amount": 700}]


def report(rows: list[dict]) -> None:
    total = sum(r["amount"] for r in rows)
    print("اليوم        المبلغ")
    print("-" * 24)
    for r in rows:
        print("%-11s %8.0f" % (r["day"], r["amount"]))
    print("-" * 24)
    print("الإجمالي     %8.0f" % total)
    if rows:
        best = max(rows, key=lambda r: r["amount"])
        print("أعلى يوم: %s بـ %.0f" % (best["day"], best["amount"]))
        print("المتوسط اليومي: %.0f" % (total / len(rows)))


if __name__ == "__main__":
    report(load(sys.argv[1] if len(sys.argv) > 1 else None))
''', "sales_report.py"),
    "expenses": ('''#!/usr/bin/env python3
"""متابع مصاريف بسيط — يشتغل من الطرفية بدون أي مكتبات."""
from __future__ import annotations

import sys

EXPENSES: list[tuple[str, float]] = [("إيجار", 4500), ("كهربا", 620), ("تسويق", 1200)]


def add(name: str, amount: float) -> None:
    EXPENSES.append((name, amount))


def summary() -> None:
    total = sum(a for _, a in EXPENSES)
    print("البند            المبلغ")
    print("-" * 28)
    for name, amount in EXPENSES:
        print("%-16s %8.0f" % (name, amount))
    print("-" * 28)
    print("الإجمالي         %8.0f" % total)
    for name, amount in sorted(EXPENSES, key=lambda x: -x[1])[:3]:
        print("• %s: %.0f%%" % (name, amount * 100 / total))


if __name__ == "__main__":
    if len(sys.argv) >= 3:
        add(sys.argv[1], float(sys.argv[2]))
    summary()
''', "expenses.py"),
    "generic": ('''#!/usr/bin/env python3
"""سكربت جاهز: يقرا بيانات، يحسب، ويطبع تقرير. عدّل القوائم تحت."""
from __future__ import annotations

ITEMS: list[tuple[str, float]] = [("البند الأول", 500), ("البند التاني", 850), ("البند التالت", 1200)]


def total() -> float:
    return sum(v for _, v in ITEMS)


def report() -> None:
    print("البند              القيمة")
    print("-" * 30)
    for name, value in ITEMS:
        print("%-18s %9.0f" % (name, value))
    print("-" * 30)
    print("الإجمالي           %9.0f" % total())
    print("المتوسط            %9.0f" % (total() / len(ITEMS)))


if __name__ == "__main__":
    report()
''', "script.py"),
}


def make_py(spec: dict) -> tuple[bytes, str]:
    topic = (spec.get("topic") or spec.get("title") or "").lower()
    key = "sales" if any(w in topic for w in ("مبيعات", "بيع", "sales")) else (
        "expenses" if any(w in topic for w in ("مصاريف", "مصروف", "expense", "budget")) else "generic")
    code, name = _PY_TEMPLATES[key]
    return code.encode("utf-8"), _slug(spec.get("title") or "script", "py")


def make(kind: str, spec: dict) -> tuple[bytes, str]:
    kind = (kind or "").lower()
    if kind in ("word", "docx", "doc"):
        return make_docx(spec)
    if kind in ("excel", "xlsx", "sheet"):
        return make_xlsx(spec)
    if kind in ("powerpoint", "pptx", "slides", "presentation"):
        return make_pptx(spec)
    if kind in ("py", "python"):
        return make_py(spec)
    if kind in ("txt", "text"):
        return make_txt(spec)
    if kind in ("html", "htm"):
        return make_html_doc(spec)
    if kind in ("csv",):
        return make_csv(spec)
    return make_pdf(spec)


KINDS = {"pdf": "PDF", "docx": "Word", "xlsx": "Excel", "pptx": "PowerPoint",
         "py": "Python", "txt": "نص", "html": "HTML", "csv": "CSV"}
MIME = {"pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "py": "text/x-python", "txt": "text/plain; charset=utf-8",
        "html": "text/html; charset=utf-8", "csv": "text/csv; charset=utf-8"}
