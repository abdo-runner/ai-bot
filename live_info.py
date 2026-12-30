"""معلومات حيّة — طبقة بتجيب آخر الأخبار من نت مجاني بدون أي مفتاح.

الفكرة: موديل الذكاء الاصطناعي ذاكرته قديمة، فمينفعش يجاوب عن حاضر (لاعب في نادي إيه،
سعر الدولار، مين رئيس، آخر خبر) من ذاكرته. الطبقة دي بتجيب عناوين حديثة من Google News RSS
وWikipedia، وبتتحط في البرومبت كـ«معلومات حيّة» مع تاريخ النهاردة.

كل حاجة هنا بدون مفاتيح ولا كوتة، والنداء له سقف زمني صغير عشان الرد مايتأخرش.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request

UA = {
    "User-Agent": "ZakaiBot/1.0 (+https://ai-bot-xxif.onrender.com; personal assistant) "
                  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
    "Accept-Language": "ar,en;q=0.8",
}

# كلمات بتقول إن السؤال عن حاضر/واقع متغير — مش عن معلومة ثابتة
LIVE_WORDS = (
    "دلوقتي", "دلوقت", "حالياً", "حاليا", "الحالي", "الحالية", "النهاردة", "النهارده",
    "امبارح", "أمس", "بكرة", "بكره", "آخر", "أحدث", "اخر", "احدث", "جديد", "الجديد",
    "أخبار", "اخبار", "خبر", "انتقل", "انتقال", "توقيع", "وقع", "صفقة", "بيع", "شرا",
    "لاعب", "لاعبين", "نادي", "النادي", "فريق", "منتخب", "ماتش", "مباراة", "الدوري",
    "كأس", "هدف", "هداف", "ترتيب", "نتيجة", "بطل", "مدرب", "رئيس", "وزير", "حكومة",
    "سعر", "أسعار", "اسعار", "الدولار", "الجنيه", "الذهب", "بورصة", "عملة", "تضخم",
    "فيلم", "مسلسل", "أغنية", "اغنية", "مهرجان", "حفلة", "جوايز", "جائزة",
    "شركة", "أسهم", "اسهم", "إصدار", "اصدار", "نسخة", "تحديث", "موديل",
    "مين", "إيه رأيك في", "ايه رأيك في", "مين بيلعب", "فين بيلعب", "بيلعب فين",
    "بكام", "كام سعر", "أمتى", "امتى", "امتى", "متى",
)

# كلمات بتقول إن السؤال عن معلومة ثابتة (تاريخ/علوم) — مش محتاج نت
STATIC_HINTS = ("عاصمة", "عدد سكان", "متى اتولد", "تاريخ", "تعريف", "يعني إيه", "يعنى ايه")


def needs_live(text: str) -> bool:
    """هل السؤال محتاج معلومة حديثة من النت؟"""
    low = (text or "").strip().lower()
    if len(low) < 4:
        return False
    if any(word in low for word in STATIC_HINTS) and not any(
            w in low for w in ("دلوقتي", "حالياً", "حاليا", "آخر", "أحدث", "اخر", "احدث")):
        return False
    return any(word in low for word in LIVE_WORDS)


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", text).strip()


def _get(url: str, timeout: float = 4.0, data: bytes | None = None) -> str:
    req = urllib.request.Request(url, data=data, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def google_news(query: str, limit: int = 5) -> list[dict]:
    """عناوين أخبار حديثة من Google News RSS — مجاني وبدون مفتاح."""
    items: list[dict] = []
    for hl, gl, ceid in (("ar", "EG", "EG:ar"), ("en", "US", "US:en")):
        try:
            url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
                {"q": query, "hl": hl, "gl": gl, "ceid": ceid})
            raw = _get(url)
            blocks = re.findall(r"<item>(.*?)</item>", raw, re.S)[:limit]
            for block in blocks:
                title = re.search(r"<title>(.*?)</title>", block, re.S)
                pub = re.search(r"<pubDate>(.*?)</pubDate>", block, re.S)
                src = re.search(r"<source[^>]*>(.*?)</source>", block, re.S)
                if not title:
                    continue
                items.append({
                    "title": _strip_html(title.group(1))[:180],
                    "date": _strip_html(pub.group(1))[:40] if pub else "",
                    "source": _strip_html(src.group(1))[:60] if src else "Google News",
                })
        except Exception:  # noqa: BLE001
            continue
        if items:
            break
    return items[:limit]


def wikipedia(query: str, limit: int = 2) -> list[dict]:
    """ملخص قصير من ويكيبيديا (عربي الأول) — للتعريفات والأشخاص."""
    out: list[dict] = []
    for lang in ("ar", "en"):
        try:
            url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "query", "list": "search", "srsearch": query,
                "format": "json", "srlimit": limit})
            data = json.loads(_get(url))
            for hit in data.get("query", {}).get("search", [])[:limit]:
                out.append({"title": hit.get("title", ""),
                            "snippet": _strip_html(hit.get("snippet", ""))[:220],
                            "source": f"Wikipedia ({lang})"})
        except Exception:  # noqa: BLE001
            continue
        if out:
            break
    return out


def duckduckgo(query: str, limit: int = 4) -> list[dict]:
    """DuckDuckGo lite — آخر حل لأنه ساعات بيطلب كابتشا من سيرفرات الداتا سنتر."""
    try:
        data = urllib.parse.urlencode({"q": query}).encode()
        html = _get("https://lite.duckduckgo.com/lite/", data=data)
    except Exception:  # noqa: BLE001
        return []
    text = _strip_html(html)
    if "challenge" in text.lower() and "duck" in text.lower():
        return []
    rows = re.findall(r'class="result-link"[^>]*>(.*?)</a>', html, re.S)[:limit]
    return [{"title": _strip_html(r)[:180], "source": "DuckDuckGo"} for r in rows if r]


def fetch(query: str, limit: int = 5, budget: float = 4.5) -> dict:
    """بيدور على معلومة حديثة بأسرع مصدر متاح، وبيرجع اللي لقاه + التوقيت."""
    started = time.time()
    engines: list[tuple[str, list[dict]]] = []
    for name, fn in (("google-news", google_news), ("wikipedia", wikipedia), ("duckduckgo", duckduckgo)):
        if time.time() - started > budget:
            break
        items = fn(query, limit)
        engines.append((name, items))
        if items:
            return {"engine": name, "items": items[:limit],
                    "ms": int((time.time() - started) * 1000)}
    return {"engine": "none", "items": [], "ms": int((time.time() - started) * 1000)}


def _parse_date(raw: str):
    """تاريخ الخبر كـdatetime، أو None."""
    if not raw:
        return None
    try:
        from email.utils import parsedate_to_datetime  # noqa: PLC0415
        return parsedate_to_datetime(raw)
    except Exception:  # noqa: BLE001
        return None


def fresh_items(items: list[dict], days: int = 45) -> tuple[list[dict], str]:
    """يرجّع (الأخبار الحديثة بس مرتبة بالأحدث، تاريخ أحدث خبر قديم لو مفيش حديث)."""
    from datetime import datetime, timedelta, timezone  # noqa: PLC0415
    dated = []
    for item in items:
        dt = _parse_date(item.get("date", ""))
        if dt is None:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dated.append((dt, item))
    if not dated:
        return items[:5], ""
    dated.sort(key=lambda pair: pair[0], reverse=True)
    # المرجع هو النهاردة مش أحدث خبر — عشان خبر قديم مايتقالش عليه «حاضر»
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    fresh = [item for dt, item in dated if dt >= cutoff]
    stale = "" if fresh else _short_date(dated[0][1].get("date", ""))
    return fresh, stale


AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
             "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def _short_date(raw: str) -> str:
    """تاريخ الخبر بصيغة عربية قصيرة: 30 ديسمبر 2026."""
    if not raw:
        return ""
    try:
        from email.utils import parsedate_to_datetime  # noqa: PLC0415
        dt = parsedate_to_datetime(raw)
        return f"{dt.day} {AR_MONTHS[dt.month - 1]} {dt.year}"
    except Exception:  # noqa: BLE001
        return raw[:20]


def context_block(query: str, today: str = "") -> str:
    """بلوك «معلومات حيّة»: أخبار حديثة بس + تاريخ كل خبر — ولو مفيش حديث يمنع التخمين."""
    result = fetch(query)
    items = result.get("items") or []
    if not items:
        return ""
    fresh, stale_date = fresh_items(items, days=45)
    if not fresh:
        head = f"تاريخ النهاردة: {today}. " if today else ""
        return (head + f"مفيش أخبار حديثة عن «{query}» — آخر خبر متاح بتاريخ {stale_date or 'قديم'}. "
                "قواعد إلزامية: قول للمستخدم بصراحة إنك مش متأكد من وضعه الحالي، "
                "وممنوع تذكر أي نادي أو رقم أو إنجاز أو تاريخ من ذاكرتك أو من أخبار قديمة. "
                "رد ٣-٤ جمل مصرية قصيرة بدون قوائم، واسأله سؤال محدد لو محتاج توضيح.")
    lines = []
    if today:
        lines.append(f"تاريخ النهاردة: {today}.")
    lines.append(f"أحدث الأخبار ({result['engine']}) عن: {query}")
    for item in fresh[:5]:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        meta = " — ".join(x for x in (_short_date(item.get("date", "")), item.get("source") or "") if x)
        lines.append(f"- {title}" + (f" ({meta})" if meta else ""))
    lines.append(
        "قواعد إلزامية: (١) السطور دي هي كل اللي تعرفه عن الموضوع — ممنوع تضيف أي معلومة من دماغك، "
        "وممنوع أي رقم أو إنجاز أو نادي مش مكتوب فوق، وممنوع تعتبر خبر قديم إنه حاصل دلوقتي — لو تاريخ الخبر قديم قول تاريخه بصراحة. "
        "(٢) ابدأ بالوضع الحالي اللي الأخبار بتقوله، وبعدين رأيك فيه. "
        "(٣) لو الأخبار مش كفاية، قول إنك مش متأكد ومتخمنش. "
        "(٤) رد ٣-٤ جمل مصرية قصيرة، بدون قوائم ولا ترقيم ولا عناوين.")
    return "\n".join(lines)
