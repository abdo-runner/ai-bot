"""رسائل الأونبوردنج جوه البوت — نصوص قصيرة وكلام عادي من غير أزرار."""
from __future__ import annotations

import os

import accounts

WELCOME = (
    "أنا زكاي 👋\n"
    "بجيب الأفكار، وأكتب السكربت، وأعمل الفيديو، وأنشره على قناتك في الميعاد اللي تختاره.\n"
    "بشتغل مع يوتيوب، فيسبوك، إنستجرام، تيك توك، تليجرام وX.\n\n"
    "معاك قناة إيه؟"
)

WELCOME_BACK = (
    "أهلًا بعودتك {name} 👋\n"
    "قناتك شغالة. عايز محتوى إيه النهاردة؟"
)

ASK_CHANNEL = (
    "تمام. حط بيانات قناتك من اللينك ده (صالح ٣٠ دقيقة ومرة واحدة).\n"
    "الباسورد بيتخزن مشفّر ومش بيعدي هنا خالص:\n{link}"
)

CHANNEL_WORDS = ("قناة", "قناتي", "بيدج", "صفحة", "channel", "page")


def welcome(name: str, existing: bool) -> str:
    return (WELCOME_BACK.format(name=name) if existing else WELCOME)


def _tg_link() -> str:
    from onboard import link  # noqa: PLC0415
    return link


def handle_intent(text: str, tg_id: int) -> str | None:
    """بيرجّع رد جاهز أو None لو الرسالة مش من نطاق الأونبوردنج."""
    low = (text or "").strip().lower()
    if not low:
        return None

    from onboard import link, referral_status, second_channel_offer  # noqa: PLC0415

    # قناة تانية
    if ("قناة تانية" in low or "قناه تانية" in low or "قناة تانيه" in low
            or "second channel" in low):
        email = f"tg{tg_id}@zakai.local"
        country = os.environ.get("DEFAULT_COUNTRY", "EG")
        offer = second_channel_offer(email, country)
        buy = link(tg_id)
        if buy:
            offer += "\n" + buy.replace("/join/", "/buy/")
        return offer

    # فيديوهات زيادة / إحالات
    if ("فيديوهين" in low or "فيديو زيادة" in low or "فيديوهات زيادة" in low
            or "احالات" in low or "إحالات" in low or "referral" in low):
        email = f"tg{tg_id}@zakai.local"
        return referral_status(email)

    # عايز تدير قناته
    if any(w in low for w in CHANNEL_WORDS) and ("ادير" in low or "دير" in low
                                                 or "أضيف" in low or "اضيف" in low
                                                 or "عندي" in low or "معايا" in low):
        lnk = link(tg_id)
        if lnk:
            return ASK_CHANNEL.format(link=lnk)
    return None


def remember_ref(tg_id: int, code: str) -> None:
    from onboard import remember_ref as _r  # noqa: PLC0415
    _r(tg_id, code)
