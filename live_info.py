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


def context_block(query: str, today: str = "") -> str:
    """نص جاهز يتحط في البرومبت كـ«معلومات حيّة»، أو فاضي لو مفيش حاجة."""
    result = fetch(query)
    items = result.get("items") or []
    if not items:
        return ""
    lines = []
    if today:
        lines.append(f"تاريخ النهاردة: {today}.")
    lines.append(f"معلومات حيّة اتجابت دلوقتي من {result['engine']} عن: {query}")
    for item in items:
        bits = [item.get("title") or ""]
        if item.get("snippet"):
            bits.append(item["snippet"])
        meta = " — ".join(x for x in (item.get("source"), item.get("date")) if x)
        lines.append("- " + " | ".join(b for b in bits if b) + (f" ({meta})" if meta else ""))
    lines.append(
        "قواعد إلزامية: (١) المعلومات دي هي الحاضر — أي اسم نادي أو فريق أو جهة أو رقم فيها هو الصح دلوقتي، "
        "وممنوع تذكر نادي/جهة قديمة كأنها وضعه الحالي حتى لو ذاكرتك بتقول كده؛ لو ذكرت الماضي قول صريح إنه كان قبل كده. "
        "(٢) ابدأ بالوضع الحالي من العناوين، وبعدين رأيك. "
        "(٣) لو المعلومات مش كفاية أو متضاربة، قول إنك مش متأكد ومتخمنش من ذاكرة قديمة. "
        "(٤) رد قصير: ٣-٤ جمل مصرية، بدون قوائم ولا ترقيم ولا عناوين، زي واحد صاحبه بيسأله. "
        "(٥) ممنوع تمامًا أي معلومة مش موجودة في السطور اللي فوق: مفيش تواريخ ولا أرقام ولا أسماء "
        "ولا أحداث من دماغك — لو حاجة مش في البلوك، متقولهاش خالص حتى لو متأكد منها.")
    return "\n".join(lines)
