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
import re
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
def register(bot, kv, reciters=None) -> None:
    """kv = كلاس KeyValue بتاع البوت (تخزين دائم في Turso).

    reciters = دالة async بترجّع لستة القرّاء (من ai_bot_final2).
    """
    CTX["reciters"] = reciters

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

    CTX.update(send_page=send_page, get_int=get_int, get_value=get_value,
               set_value=set_value, fetch_timings=fetch_timings, local_now=local_now,
               page_key=page_key, tasbih_key=tasbih_key)
    logger.info("quran sections registered")


async def _answer(bot, call: CallbackQuery, text: str | None = None) -> None:
    try:
        await bot.answer_callback_query(call.id, text or None)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ الكلام بدل الأزرار
_SURAH_RAW = "الفاتحة 1|البقرة 2|آل عمران 50|النساء 77|المائدة 106|الأنعام 128|الأعراف 151|الأنفال 177|التوبة 187|يونس 208|هود 221|يوسف 235|الرعد 249|ابراهيم 255|الحجر 262|النحل 267|الإسراء 282|الكهف 293|مريم 305|طه 312|الأنبياء 322|الحج 332|المؤمنون 342|النور 350|الفرقان 359|الشعراء 367|النمل 377|القصص 385|العنكبوت 396|الروم 404|لقمان 411|السجدة 415|الأحزاب 418|سبإ 428|فاطر 434|يس 440|الصافات 446|ص 453|الزمر 458|غافر 467|فصلت 477|الشورى 483|الزخرف 489|الدخان 496|الجاثية 499|الأحقاف 502|محمد 507|الفتح 511|الحجرات 515|ق 518|الذاريات 520|الطور 523|النجم 526|القمر 528|الرحمن 531|الواقعة 534|الحديد 537|المجادلة 542|الحشر 545|الممتحنة 549|الصف 551|الجمعة 553|المنافقون 554|التغابن 556|الطلاق 558|التحريم 560|الملك 562|القلم 564|الحاقة 566|المعارج 568|نوح 570|الجن 572|المزمل 574|المدثر 575|القيامة 577|الانسان 578|المرسلات 580|النبإ 582|النازعات 583|عبس 585|التكوير 586|الإنفطار 587|المطففين 587|الإنشقاق 589|البروج 590|الطارق 591|الأعلى 591|الغاشية 592|الفجر 593|البلد 594|الشمس 595|الليل 595|الضحى 596|الشرح 596|التين 597|العلق 597|القدر 598|البينة 598|الزلزلة 599|العاديات 599|القارعة 600|التكاثر 600|العصر 601|الهمزة 601|الفيل 601|قريش 602|الماعون 602|الكوثر 602|الكافرون 603|النصر 603|المسد 603|الإخلاص 604|الفلق 604|الناس 604"
SURAHS = tuple((p.rsplit(" ", 1)[0], int(p.rsplit(" ", 1)[1])) for p in _SURAH_RAW.split("|"))


def _norm(text: str) -> str:
    """تطبيع عربي للمقارنة: من غير تشكيل ولا همزات ولا علامات."""
    t = (text or "").translate(_ASCII_DIGITS)
    t = re.sub(r"[\u064B-\u0652\u0670\u0640]", "", t)
    for a, b in (("\u0623", "\u0627"), ("\u0625", "\u0627"), ("\u0622", "\u0627"),
                 ("\u0649", "\u064A"), ("\u0629", "\u0647"), ("\u0624", "\u0648"),
                 ("\u0626", "\u064A")):
        t = t.replace(a, b)
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def _bare(name: str) -> str:
    return name[2:] if name.startswith("\u0627\u0644") else name


def _has(t: str, word: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", t))


_SURAH_NORM = tuple((_norm(n), p) for n, p in SURAHS)
_CITY_NORM = tuple((_norm(n), n, e) for n, e in CITIES)


def surah_page(text: str) -> int | None:
    t = _norm(text)
    best = None
    for name, page in _SURAH_NORM:
        for form in {name, _bare(name)}:
            if len(form) >= 3 and _has(t, form) and (best is None or len(form) > best[0]):
                best = (len(form), page)
    return best[1] if best else None


def find_city(text: str):
    t = _norm(text)
    for name, ar_name, en in _CITY_NORM:
        if _has(t, _bare(name)):
            return ar_name, en
    return None

CTX: dict = {}          # الدوال اللي جوه register()، عشان الكلام يوصلها

PRAYER_WORDS = ("مواقيت", "المواقيت", "موعد الصلاه", "ميعاد الصلاه", "اوقات الصلاه",
                "اذان", "الاذان", "وقت الصلاه")
PRAYER_KEYS = (("الفجر", "Fajr"), ("الشروق", "Sunrise"), ("الظهر", "Dhuhr"),
               ("العصر", "Asr"), ("المغرب", "Maghrib"), ("العشاء", "Isha"))
TASBIH_WORDS = ("تسبيح", "التسبيح", "سبح", "سبحان", "استغفر")
READER_WORDS = ("قاري", "القاري", "قراء", "القراء", "استمع", "اسمع", "اسمعلي", "سمعني")
NEXT_WORDS = ("التالي", "تالي", "اللي بعده", "بعدها")
PREV_WORDS = ("السابق", "سابق", "اللي قبله", "قبلها")
QURAN_WORDS = ("مصحف", "المصحف", "قران", "القران")


def _prayer_in(t: str):
    for name, key in PRAYER_KEYS:
        if _has(t, _norm(name)):
            return key
    return None


def _is_prayer(t: str) -> bool:
    if any(_has(t, _norm(w)) for w in PRAYER_WORDS):
        return True
    return bool(_prayer_in(t)) and any(w in t for w in ("امتي", "امتى", "وقت", "كام", "النهارده"))


def _is_tasbih(t: str) -> bool:
    return t in {"سبح", "سبحان", "تسبيح", "التسبيح"} or any(_has(t, _norm(w)) for w in TASBIH_WORDS[:2])


def _is_readers(t: str) -> bool:
    return any(_has(t, _norm(w)) for w in READER_WORDS)


def _is_quran(t: str) -> bool:
    return any(_has(t, _norm(w)) for w in QURAN_WORDS) or _has(t, "سوره")


def _kbd(rows):
    kb = InlineKeyboardMarkup(row_width=1)
    for label, data in rows:
        kb.row(InlineKeyboardButton(label, callback_data=data))
    return kb


async def _send_tasbih(bot, chat_id: int) -> None:
    count = await CTX["get_int"](CTX["tasbih_key"](chat_id), 0)
    await bot.send_message(chat_id, tasbih_text(count), parse_mode="HTML",
                           reply_markup=tasbih_kb(count))


async def _send_prayer(bot, chat_id: int, text: str) -> None:
    city = find_city(text) or await _last_city()
    city_ar, city_en = city
    body, payload, now = FAIL_PRAYER, None, None
    try:
        payload = await CTX["fetch_timings"](city_ar, city_en)
        now = await CTX["local_now"]()
        body = prayer_text(city_ar, payload, now)
        await CTX["set_value"]("qs:city", city_en)
    except Exception as exc:  # noqa: BLE001
        logger.warning("prayer text fetch failed: %s", type(exc).__name__)
    focus = _prayer_in(_norm(text))
    if payload and now and focus:
        raw = str((payload.get("timings") or {}).get(focus) or "").split(" ")[0]
        if raw:
            body = "🕌 %s النهاردة: <b>%s</b>\n\n%s" % (
                AR_NAME.get(focus, focus), clock_12(raw), body)
    await bot.send_message(chat_id, body, parse_mode="HTML", reply_markup=cities_kb())


async def _last_city():
    try:
        saved = await CTX["get_value"]("qs:city", "Cairo")
    except Exception:  # noqa: BLE001
        saved = "Cairo"
    for name, en in CITIES:
        if en == saved:
            return name, en
    return CITIES[0]


async def _send_quran(bot, chat_id: int, page) -> None:
    if page is None:
        page = await CTX["get_int"](CTX["page_key"](chat_id), 1)
    try:
        await CTX["send_page"](chat_id, page)
        await CTX["set_value"]("qs:nav:%s" % chat_id, str(int(time.time())))
    except Exception:  # noqa: BLE001
        logger.exception("quran text open failed")
        await bot.send_message(chat_id, "مش قادر أعرض صفحة المصحف دلوقتي. جرّب تاني بعد شوية.")


async def _nav(bot, chat_id: int, t: str) -> bool:
    key = "qs:nav:%s" % chat_id
    last = await CTX["get_int"](key, 0)
    if not last or int(time.time()) - last > 3600:
        return False
    page = await CTX["get_int"](CTX["page_key"](chat_id), 1)
    page += 1 if t in {_norm(w) for w in NEXT_WORDS} else -1
    if page < 1:
        await bot.send_message(chat_id, "دي أول صفحة في المصحف 📖")
        return True
    if page > PAGES:
        await bot.send_message(chat_id, "دي آخر صفحة في المصحف 📖")
        return True
    await _send_quran(bot, chat_id, page)
    return True


async def _send_reciters(bot, chat_id: int, text: str) -> bool:
    getter = CTX.get("reciters")
    reciters = []
    if getter is not None:
        try:
            reciters = list(await getter() or [])
        except Exception:  # noqa: BLE001
            reciters = []
    if not reciters:
        await bot.send_message(chat_id, "لستة القرّاء مش جاهزة دلوقتي. جرّب تاني بعد شوية.")
        return True
    t = _norm(text)
    hit = -1
    for i, rec in enumerate(reciters):
        words = [_norm(w) for w in str(rec.get("name") or "").split()]
        if any(len(w) >= 4 and _has(t, w) for w in words):
            hit = i
            break
    order = ([hit] if hit >= 0 else []) + [i for i in range(len(reciters)) if i != hit]
    head = ("🎧 %s — دوس عليه:" % reciters[hit]["name"]) if hit >= 0 else "🎧 القرّاء — دوس على اللي تحبه:"
    rows = [(reciters[i]["name"], "vc:setrec:%d" % i) for i in order[:8]]
    await bot.send_message(chat_id, head, reply_markup=_kbd(rows))
    return True


async def try_text(bot, message, text) -> bool:
    """بيرجّع True لو الرسالة دي بتاعة قسم من الأقسام واتردّ عليها."""
    if not CTX or not (text or "").strip():
        return False
    chat_id = message.chat.id
    t = _norm(text)
    if _is_tasbih(t):
        await _send_tasbih(bot, chat_id)
        return True
    if _is_readers(t):
        return await _send_reciters(bot, chat_id, text)
    if _is_prayer(t):
        await _send_prayer(bot, chat_id, text)
        return True
    if t in {_norm(w) for w in NEXT_WORDS + PREV_WORDS}:
        return await _nav(bot, chat_id, t)
    found = re.search(r"صفحه\s*(\d{1,3})", t)
    page = int(found.group(1)) if found else surah_page(text)
    if page is not None or _is_quran(t):
        await _send_quran(bot, chat_id, page)
        return True
    return False
