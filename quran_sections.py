"""أقسام القرآن الكريم ومواقيت الصلاة والتسبيح: كلها أزرار، من غير أي أمر ظاهر للمستخدم.

بيتسجّل من ai_bot_final2.register() بسطر واحد:
    import quran_sections
    quran_sections.register(bot, KeyValue)

مفيش أي توكن أو مفتاح هنا:
  * صور المصحف من quran.ksu.edu.sa (٦٠٤ صفحة PNG جاهزة).
  * المواقيت من api.aladhan.com (مجاني، من غير مفتاح) · مصر (country=EG) وطريقة الحساب ٥
    (الهيئة المصرية العامة للمساحة).
  * المواقيت بتتكاش ساعة لكل مدينة، ووقت الصلاة الجاي بيبان في الأول.
  * عدّاد التسبيح بيتخزّن في القاعدة (KeyValue → Turso) مش في الذاكرة، فمابيضيعش مع restart.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone

import aiohttp
from telebot.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

logger = logging.getLogger("quran_sections")

# ------------------------------------------------------------------ ثوابت
QURAN_LABEL = "📖 القرآن الكريم"
PRAYER_LABEL = "🕌 مواقيت الصلاة"
TASBIH_LABEL = "📿 التسبيح"
SECTION_BUTTONS = (QURAN_LABEL, PRAYER_LABEL, TASBIH_LABEL)

PAGES = 604
PAGE_URL = "https://quran.ksu.edu.sa/png_big/%d.png"
PRAYER_API = "https://api.aladhan.com/v1/timingsByCity"
TIME_API = "https://api.aladhan.com/v1/currentTime"
PRAYER_TTL = 3600          # كاش المواقيت: ساعة
OFFSET_TTL = 1800          # كاش فرق التوقيت: نص ساعة

CITIES = (
    ("القاهرة", "Cairo"),
    ("الجيزة", "Giza"),
    ("الإسكندرية", "Alexandria"),
    ("المنصورة", "Mansoura"),
    ("أسيوط", "Asyut"),
    ("طنطا", "Tanta"),
    ("بورسعيد", "Port Said"),
    ("السويس", "Suez"),
    ("الأقصر", "Luxor"),
    ("أسوان", "Aswan"),
)

PRAYER_ROWS = (
    ("الفجر", "Fajr", "🌙"),
    ("الشروق", "Sunrise", "🌅"),
    ("الظهر", "Dhuhr", "☀️"),
    ("العصر", "Asr", "🌤"),
    ("المغرب", "Maghrib", "🌇"),
    ("العشاء", "Isha", "🌃"),
)
NEXT_KEYS = ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha")
AR_NAME = {key: name for name, key, _ in PRAYER_ROWS}

AR_MONTHS = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
             "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")

WEEKDAYS = {
    "Monday": "الاتنين",
    "Tuesday": "الثلاثاء",
    "Wednesday": "الأربعاء",
    "Thursday": "الخميس",
    "Friday": "الجمعة",
    "Saturday": "السبت",
    "Sunday": "الحد",
}

_AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
_ASCII_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

FAIL_PRAYER = "مش قادر أجيب المواقيت دلوقتي. جرّب تاني بعد شوية."

_MEM: dict[str, str] = {}   # احتياطي لو القاعدة وقعت: الأقسام ماتقفش
PENDING: set[int] = set()   # شاتات مستنية رقم صفحة بعد زرار البحث


# ------------------------------------------------------------------ أدوات
def ar(value) -> str:
    """أرقام عربية-هندية للعرض."""
    return str(value).translate(_AR_DIGITS)


def to_int(text: str) -> int | None:
    """يقرا رقم من نص عربي أو إنجليزي، ويرجّع None لو مش رقم."""
    raw = (text or "").translate(_ASCII_DIGITS)
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def is_number(text: str) -> bool:
    """نص رقم صريح (عربي أو إنجليزي) وبس، عشان البحث مايمسكش كلام المستخدم العادي."""
    raw = (text or "").strip().translate(_ASCII_DIGITS)
    return bool(raw) and raw.isdigit()


def clock_12(value: str) -> str:
    """'05:18' → '٥:١٨ ص'، ١٢ ساعة عربي."""
    try:
        hour, minute = str(value).split(":")[:2]
        hour, minute = int(hour), int(minute)
    except (ValueError, AttributeError):
        return str(value)
    period = "ص" if hour < 12 else "م"
    hour = hour % 12 or 12
    return "%s:%s %s" % (ar(hour), ar("%02d" % minute), period)


def _remaining(delta: timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    hours, minutes = divmod(minutes, 60)
    if hours and minutes:
        return "%s س %s د" % (ar(hours), ar(minutes))
    if hours:
        return "%s س" % ar(hours)
    return "%s د" % ar(minutes)


def page_caption(page: int) -> str:
    return "📖 المصحف الشريف · صفحة %s من %s" % (ar(page), ar(PAGES))


def next_prayer(timings: dict, now: datetime) -> tuple[str, datetime]:
    """أول صلاة جاية بعد دلوقتي (والفجر بكرة لو اليوم خلص)."""
    today = now.date()
    for key in NEXT_KEYS:
        moment = _moment(today, timings.get(key))
        if moment and moment > now:
            return key, moment
    tomorrow = today + timedelta(days=1)
    return "Fajr", _moment(tomorrow, timings.get("Fajr")) or now


def _moment(day, value: str) -> datetime | None:
    try:
        hour, minute = str(value).split(":")[:2]
        return datetime(day.year, day.month, day.day, int(hour), int(minute))
    except (ValueError, AttributeError, TypeError):
        return None


def prayer_text(city_ar: str, payload: dict, now: datetime) -> str:
    timings = payload.get("timings") or {}
    hijri = payload.get("hijri") or {}
    gregorian = payload.get("gregorian") or {}
    weekday = _weekday(gregorian.get("weekday"))

    lines = ["🕌 <b>مواقيت الصلاة · %s</b>" % city_ar]
    date_line = "📅 %s %s %s" % (weekday, _day(gregorian.get("day")), _month_ar(gregorian.get("month")))
    if hijri:
        date_line += " · %s %s %sهـ" % (_day(hijri.get("day")), _month_ar(hijri.get("month")), ar(hijri.get("year") or ""))
    lines.append(date_line.strip())

    key, moment = next_prayer(timings, now)
    name = AR_NAME.get(key, key)
    when = clock_12(timings.get(key) or "")
    if moment.date() > now.date():
        lines.append("⏭ <b>الصلاة الجاية:</b> %s بكرة · %s" % (name, when))
    else:
        lines.append("⏭ <b>الصلاة الجاية:</b> %s · %s (بعد %s)"
                     % (name, when, _remaining(moment - now)))
    lines.append("🕐 دلوقتي: %s" % clock_12(now.strftime("%H:%M")))
    lines.append("")
    for name_ar, key2, emoji in PRAYER_ROWS:
        lines.append("%s %s  <b>%s</b>" % (emoji, name_ar, clock_12(timings.get(key2) or "")))
    lines.append("")
    lines.append("<i>المواقيت بتتحدث كل ساعة · الهيئة المصرية العامة للمساحة.</i>")
    return "\n".join(lines)


def _weekday(value) -> str:
    """أيام الأسبوع بتيجي من الـAPI قاموس {'en': 'Friday'} أو نص."""
    if isinstance(value, dict):
        value = value.get("en") or value.get("ar") or ""
    return WEEKDAYS.get(str(value), str(value))


def _day(value) -> str:
    text = str(value or "").lstrip("0")
    return ar(text or "0")


def _month_ar(month: dict | None) -> str:
    if not isinstance(month, dict):
        return ""
    if month.get("ar"):
        return str(month["ar"])
    try:
        number = int(month.get("number"))
        if 1 <= number <= 12:
            return AR_MONTHS[number - 1]
    except (TypeError, ValueError):
        pass
    return str(month.get("en") or "")


def cities_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=2)
    row: list[InlineKeyboardButton] = []
    for index, (name, _) in enumerate(CITIES):
        row.append(InlineKeyboardButton(name, callback_data="qs:city:%d" % index))
        if len(row) == 2:
            kb.row(*row)
            row = []
    if row:
        kb.row(*row)
    kb.row(InlineKeyboardButton("🏠 الأقسام", callback_data="qs:home"))
    return kb


def sections_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=2)
    kb.row(InlineKeyboardButton(QURAN_LABEL, callback_data="qs:quran"))
    kb.row(InlineKeyboardButton(PRAYER_LABEL, callback_data="qs:pray"),
           InlineKeyboardButton(TASBIH_LABEL, callback_data="qs:tb"))
    return kb


def quran_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=2)
    kb.row(InlineKeyboardButton("⬅️ السابق", callback_data="qs:mv:-1"),
           InlineKeyboardButton("التالي ➡️", callback_data="qs:mv:1"))
    kb.row(InlineKeyboardButton("🔎 بحث برقم الصفحة", callback_data="qs:ask"))
    kb.row(InlineKeyboardButton("🏠 الأقسام", callback_data="qs:home"))
    return kb


def tasbih_kb(count: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=1)
    kb.row(InlineKeyboardButton("📿 %s" % ar(count), callback_data="qs:tb:inc"))
    kb.row(InlineKeyboardButton("🔄 تصفير", callback_data="qs:tb:rst"))
    kb.row(InlineKeyboardButton("🏠 الأقسام", callback_data="qs:home"))
    return kb


def tasbih_text(count: int) -> str:
    return ("📿 <b>التسبيح</b>\n\nالعدد: <b>%s</b>\n\n"
            "دوس على الزرار الكبير كل ما تسبّح. العدد محفوظ في القاعدة، "
            "فلو البوت عمل إعادة تشغيل مابيضيعش." % ar(count))


# ------------------------------------------------------------------ التسجيل
def register(bot, kv) -> None:
    """kv = كلاس KeyValue بتاع البوت (تخزين دائم في Turso)."""

    async def get_value(key: str, default: str = "") -> str:
        try:
            value = await kv.fetch(key)
            if value not in (None, ""):
                return str(value)
        except Exception:  # noqa: BLE001
            logger.warning("kv fetch failed: %s", key)
        return _MEM.get(key, default)

    async def set_value(key: str, value: str, ttl: int | None = None) -> None:
        _MEM[key] = str(value)
        try:
            await kv.put(key, str(value), ttl=ttl)
        except Exception:  # noqa: BLE001
            logger.warning("kv put failed: %s", key)

    async def get_int(key: str, default: int = 0) -> int:
        try:
            return int(await get_value(key, str(default)))
        except ValueError:
            return default

    def page_key(chat_id: int) -> str:
        return "qs:quran:%s" % chat_id

    def tasbih_key(chat_id: int) -> str:
        return "qs:tasbih:%s" % chat_id

    async def send_page(chat_id: int, page: int) -> None:
        PENDING.discard(chat_id)
        page = max(1, min(PAGES, int(page)))
        await bot.send_photo(chat_id, PAGE_URL % page, caption=page_caption(page),
                             reply_markup=quran_kb())
        await set_value(page_key(chat_id), str(page))

    # ---------------- القرآن: الأزرار
    @bot.message_handler(func=lambda m: (m.chat.type == "private" and m.from_user is not None
                                         and (m.text or "").strip() == QURAN_LABEL))
    async def _(message: Message) -> None:
        chat_id = message.chat.id
        PENDING.discard(chat_id)
        page = await get_int(page_key(chat_id), 1)
        try:
            await send_page(chat_id, page)
        except Exception:  # noqa: BLE001
            logger.exception("quran open failed")
            await bot.send_message(chat_id, "مش قادر أعرض صفحة المصحف دلوقتي. جرّب تاني بعد شوية.")

    @bot.callback_query_handler(func=lambda c: (c.data or "") == "qs:quran")
    async def _(call: CallbackQuery) -> None:
        await _answer(bot, call)
        if call.message is None:
            return
        page = await get_int(page_key(call.message.chat.id), 1)
        try:
            await send_page(call.message.chat.id, page)
        except Exception:  # noqa: BLE001
            logger.exception("quran open (inline) failed")
            await bot.send_message(call.message.chat.id,
                                   "مش قادر أعرض صفحة المصحف دلوقتي. جرّب تاني بعد شوية.")

    @bot.callback_query_handler(func=lambda c: (c.data or "").startswith("qs:mv:"))
    async def _(call: CallbackQuery) -> None:
        if call.message is None:
            await _answer(bot, call)
            return
        chat_id = call.message.chat.id
        PENDING.discard(chat_id)
        try:
            step = int((call.data or "").split(":")[-1])
        except ValueError:
            step = 0
        current = await get_int(page_key(chat_id), 1)
        target = current + step
        if target < 1:
            await bot.answer_callback_query(call.id, "دي أول صفحة في المصحف 📖", show_alert=True)
            return
        if target > PAGES:
            await bot.answer_callback_query(call.id, "دي آخر صفحة في المصحف 📖", show_alert=True)
            return
        await _answer(bot, call)
        media = InputMediaPhoto(media=PAGE_URL % target, caption=page_caption(target))
        try:
            await bot.edit_message_media(chat_id=chat_id, message_id=call.message.message_id,
                                         media=media, reply_markup=quran_kb())
        except Exception:  # noqa: BLE001  (رسالة قديمة/اتمسحت → صورة جديدة بدل ما يفشل بصمت)
            logger.warning("edit_message_media failed, sending a new page instead")
            try:
                await send_page(chat_id, target)
                return
            except Exception:  # noqa: BLE001
                await bot.send_message(chat_id, "مش قادر أقلّب الصفحة دلوقتي. جرّب تاني.")
                return
        await set_value(page_key(chat_id), str(target))

    @bot.callback_query_handler(func=lambda c: (c.data or "") == "qs:ask")
    async def _(call: CallbackQuery) -> None:
        if call.message is None:
            await _answer(bot, call)
            return
        await _answer(bot, call)
        chat_id = call.message.chat.id
        PENDING.add(chat_id)
        cancel = InlineKeyboardMarkup(row_width=1)
        cancel.row(InlineKeyboardButton("❌ إلغاء", callback_data="qs:cancel"))
        await bot.send_message(chat_id, "ابعت رقم الصفحة اللي عايزها (من ١ لـ %s) وأنا أجبها لك."
                               % ar(PAGES), reply_markup=cancel)

    @bot.callback_query_handler(func=lambda c: (c.data or "") == "qs:cancel")
    async def _(call: CallbackQuery) -> None:
        await _answer(bot, call, "تمام")
        if call.message is None:
            return
        PENDING.discard(call.message.chat.id)
        try:
            await bot.edit_message_text(chat_id=call.message.chat.id,
                                        message_id=call.message.message_id,
                                        text="تمام، البحث اتلغى. اضغط 🔎 بحث برقم الصفحة لو حبيت.",
                                        reply_markup=None)
        except Exception:  # noqa: BLE001
            pass

    # رقم صفحة بيتبعت لوحده بعد زرار البحث (مش أمر، ومش بيمسك أي كلام تاني)
    @bot.message_handler(func=lambda m: (m.chat.type == "private" and m.from_user is not None
                                         and m.chat.id in PENDING and is_number(m.text or "")))
    async def _(message: Message) -> None:
        chat_id = message.chat.id
        number = to_int(message.text or "")
        if number is None:
            return
        if number < 1 or number > PAGES:
            await bot.send_message(chat_id, "⚠️ رقم الصفحة لازم يكون من ١ لـ %s، والمصحف %s صفحة."
                                   % (ar(PAGES), ar(PAGES)))
            return
        PENDING.discard(chat_id)
        try:
            await send_page(chat_id, number)
        except Exception:  # noqa: BLE001
            logger.exception("quran search failed")
            await bot.send_message(chat_id, "مش قادر أعرض الصفحة دلوقتي. جرّب تاني بعد شوية.")

    # ---------------- مواقيت الصلاة
    @bot.message_handler(func=lambda m: (m.chat.type == "private" and m.from_user is not None
                                         and (m.text or "").strip() == PRAYER_LABEL))
    async def _(message: Message) -> None:
        PENDING.discard(message.chat.id)
        await bot.send_message(message.chat.id, "اختار محافظتك:",
                               reply_markup=cities_kb())

    @bot.callback_query_handler(func=lambda c: (c.data or "") == "qs:pray")
    async def _(call: CallbackQuery) -> None:
        await _answer(bot, call)
        if call.message is None:
            return
        try:
            await bot.edit_message_text(chat_id=call.message.chat.id,
                                        message_id=call.message.message_id,
                                        text="اختار محافظتك:", reply_markup=cities_kb())
        except Exception:  # noqa: BLE001
            await bot.send_message(call.message.chat.id, "اختار محافظتك:", reply_markup=cities_kb())

    @bot.callback_query_handler(func=lambda c: (c.data or "").startswith("qs:city:"))
    async def _(call: CallbackQuery) -> None:
        if call.message is None:
            await _answer(bot, call)
            return
        try:
            index = int((call.data or "").split(":")[-1])
        except ValueError:
            index = -1
        if index < 0 or index >= len(CITIES):
            await _answer(bot, call)
            return
        city_ar, city_en = CITIES[index]
        await _answer(bot, call, "بجيب مواقيت %s…" % city_ar)
        chat_id = call.message.chat.id
        try:
            payload = await fetch_timings(city_ar, city_en)
            now = await local_now()
            text = prayer_text(city_ar, payload, now)
            markup = cities_kb()
        except Exception as exc:  # noqa: BLE001
            logger.warning("prayer fetch failed for %s: %s", city_en, type(exc).__name__)
            text, markup = FAIL_PRAYER, cities_kb()
        try:
            await bot.edit_message_text(chat_id=chat_id, message_id=call.message.message_id,
                                        text=text, parse_mode="HTML", reply_markup=markup)
        except Exception:  # noqa: BLE001
            await bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=markup)

    # ---------------- التسبيح
    @bot.message_handler(func=lambda m: (m.chat.type == "private" and m.from_user is not None
                                         and (m.text or "").strip() == TASBIH_LABEL))
    async def _(message: Message) -> None:
        PENDING.discard(message.chat.id)
        count = await get_int(tasbih_key(message.chat.id), 0)
        await bot.send_message(message.chat.id, tasbih_text(count), parse_mode="HTML",
                               reply_markup=tasbih_kb(count))

    @bot.callback_query_handler(func=lambda c: (c.data or "").startswith("qs:tb"))
    async def _(call: CallbackQuery) -> None:
        if call.message is None:
            await _answer(bot, call)
            return
        chat_id = call.message.chat.id
        key = tasbih_key(chat_id)
        count = await get_int(key, 0)
        action = (call.data or "").split(":")[-1]
        if action == "inc":
            count += 1
            await set_value(key, str(count))
        elif action == "rst":
            count = 0
            await set_value(key, str(count))
        await _answer(bot, call)
        try:
            await bot.edit_message_text(chat_id=chat_id, message_id=call.message.message_id,
                                        text=tasbih_text(count), parse_mode="HTML",
                                        reply_markup=tasbih_kb(count))
        except Exception:  # noqa: BLE001
            pass

    # ---------------- رجوع للأقسام
    @bot.callback_query_handler(func=lambda c: (c.data or "") == "qs:home")
    async def _(call: CallbackQuery) -> None:
        await _answer(bot, call)
        if call.message is None:
            return
        PENDING.discard(call.message.chat.id)
        try:
            await bot.edit_message_text(chat_id=call.message.chat.id,
                                        message_id=call.message.message_id,
                                        text="أقسام زكاي:", reply_markup=sections_kb())
        except Exception:  # noqa: BLE001
            await bot.send_message(call.message.chat.id, "أقسام زكاي:", reply_markup=sections_kb())

    # ---------------- الشبكة
    async def fetch_timings(city_ar: str, city_en: str) -> dict:
        cache_key = "qs:prayer:%s" % city_en
        cached = await get_value(cache_key)
        if cached:
            try:
                return json.loads(cached)
            except ValueError:
                pass
        params = {"city": city_en, "country": "EG", "method": 5}
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(PRAYER_API, params=params) as response:
                if response.status != 200:
                    raise RuntimeError("aladhan status %s" % response.status)
                body = await response.json(content_type=None)
        data = (body or {}).get("data") or {}
        timings = data.get("timings") or {}
        if not timings.get("Fajr"):
            raise RuntimeError("aladhan returned no timings")
        payload = {
            "timings": {name: timings.get(name) for _, name, _ in PRAYER_ROWS},
            "hijri": (data.get("date") or {}).get("hijri") or {},
            "gregorian": (data.get("date") or {}).get("gregorian") or {},
        }
        await set_value(cache_key, json.dumps(payload, ensure_ascii=False), ttl=PRAYER_TTL)
        return payload

    async def local_now() -> datetime:
        """وقت القاهرة دلوقتي، من غير الاعتماد على tzdata (مصر فيها توقيت صيفي)."""
        offset = await cairo_offset()
        # بدون tzinfo: كل الحسابات بعد كده على نفس الساعة المحلية (القاهرة)
        return (datetime.now(timezone.utc) + timedelta(seconds=offset)).replace(tzinfo=None)

    async def cairo_offset() -> int:
        cached = await get_value("qs:prayer:offset")
        if cached:
            try:
                return int(cached)
            except ValueError:
                pass
        offset = 2 * 3600
        try:
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(TIME_API, params={"zone": "Africa/Cairo"}) as response:
                    if response.status == 200:
                        body = await response.json(content_type=None)
                        hour, minute = str((body or {}).get("data") or "").split(":")[:2]
                        utc = datetime.now(timezone.utc)
                        local_minutes = int(hour) * 60 + int(minute)
                        utc_minutes = utc.hour * 60 + utc.minute
                        diff = (local_minutes - utc_minutes) * 60
                        while diff < -12 * 3600:
                            diff += 24 * 3600
                        while diff > 12 * 3600:
                            diff -= 24 * 3600
                        offset = int(round(diff / 900.0)) * 900
        except Exception as exc:  # noqa: BLE001
            logger.warning("cairo offset lookup failed (%s)، بستخدم +٢", type(exc).__name__)
            try:
                from zoneinfo import ZoneInfo  # noqa: PLC0415
                offset = int(datetime.now(ZoneInfo("Africa/Cairo")).utcoffset().total_seconds())
            except Exception:  # noqa: BLE001
                offset = 2 * 3600
        await set_value("qs:prayer:offset", str(offset), ttl=OFFSET_TTL)
        return offset

    logger.info("quran sections registered")


async def _answer(bot, call: CallbackQuery, text: str | None = None) -> None:
    try:
        await bot.answer_callback_query(call.id, text or None)
    except Exception:  # noqa: BLE001
        pass
