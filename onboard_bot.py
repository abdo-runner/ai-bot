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

# حالات مؤقتة في الذاكرة: مين مستني يبعت صورة تحويل، ومين مستني رقم المُحوِّل.
AWAIT = {}


def await_payment(tg_id: int) -> None:
    AWAIT[int(tg_id)] = {"step": "photo", "payment": 0}


def awaiting(tg_id: int) -> dict | None:
    return AWAIT.get(int(tg_id))


def set_step(tg_id: int, step: str, payment: int = 0) -> None:
    AWAIT[int(tg_id)] = {"step": step, "payment": int(payment)}


def clear(tg_id: int) -> None:
    AWAIT.pop(int(tg_id), None)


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

    from onboard import link, pay_link, referral_status, second_channel_offer  # noqa: PLC0415

    # قناة تانية
    if ("قناة تانية" in low or "قناه تانية" in low or "قناة تانيه" in low
            or "second channel" in low):
        email = f"tg{tg_id}@zakai.local"
        country = os.environ.get("DEFAULT_COUNTRY", "EG")
        offer = second_channel_offer(email, country)
        pay = pay_link(tg_id)
        if pay:
            offer += ("\nحوّل على الرقم اللي تحت، وارفع صورة التحويل ورقم المُحوِّل من اللينك ده "
                      "(صالح ٧ أيام):\n" + pay)
            offer += "\nأو ابعت صورة التحويل هنا مع رقم المُحوِّل في نفس الرسالة."
            await_payment(tg_id)
        return offer

    # طرق الدفع
    if ("طرق الدفع" in low or "ازاي ادفع" in low or "إزاي أدفع" in low
            or "فودافون كاش" in low or "vodafone" in low):
        import commerce  # noqa: PLC0415
        await_payment(tg_id)
        return commerce.methods_text()

    # فيديوهات زيادة / إحالات
    if ("فيديوهين" in low or "فيديو زيادة" in low or "فيديوهات زيادة" in low
            or "احالات" in low or "إحالات" in low or "referral" in low):
        email = f"tg{tg_id}@zakai.local"
        return referral_status(email)

    # عايز يدير قناته / يضيف قناة
    if any(w in low for w in CHANNEL_WORDS) and ("ادير" in low or "دير" in low
                                                 or "أضيف" in low or "اضيف" in low
                                                 or "عندي" in low or "معايا" in low):
        email = f"tg{tg_id}@zakai.local"
        items = accounts.channels(email)
        if len(items) >= 2:
            return "عندك قناتين خلاص — الحد الأقصى قناتين مع البوت."
        if items and not accounts.second_channel_state(email).get("unlocked"):
            country = os.environ.get("DEFAULT_COUNTRY", "EG")
            offer = second_channel_offer(email, country)
            pay = pay_link(tg_id)
            if pay:
                offer += ("\nارفع صورة التحويل ورقم المُحوِّل من اللينك ده (صالح ٧ أيام):\n" + pay
                          + "\nأو ابعت صورة التحويل هنا مع رقم المُحوِّل.")
                await_payment(tg_id)
            return offer
        lnk = link(tg_id)
        if lnk:
            return ASK_CHANNEL.format(link=lnk)
    return None


def remember_ref(tg_id: int, code: str) -> None:
    from onboard import remember_ref as _r  # noqa: PLC0415
    _r(tg_id, code)
