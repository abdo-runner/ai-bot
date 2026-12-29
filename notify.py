"""إشعارات تليجرام من كود متزامن (Flask) — من غير ما نوقف الطلب.

الفكرة: البوت شغال في event loop جوه thread تاني (app._holder). أي كود Flask
بيحتاج يبعت رسالة بيستخدم run_coroutine_threadsafe على الـloop ده.

كل الدوال هنا آمنة: لو البوت لسه مش جاهز بترجّع False بدل ما ترمي استثناء.
"""
from __future__ import annotations

import asyncio
import os


def bot_and_loop():
    try:
        from app import _holder  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None, None
    return _holder.get("bot"), _holder.get("loop")


def admin_id() -> int:
    try:
        return int(os.environ.get("ADMIN_ID") or 0)
    except ValueError:
        return 0


def send(chat_id: int, text: str = "", markup=None, photo: str = "") -> bool:
    """يبعت رسالة أو صورة. photo: مسار ملف أو file_id من تليجرام."""
    bot, loop = bot_and_loop()
    if not bot or not loop or not chat_id:
        return False

    async def _go():
        if photo:
            if os.path.exists(photo):
                with open(photo, "rb") as fh:
                    return await bot.send_photo(chat_id, fh, caption=(text or "")[:1000],
                                                reply_markup=markup)
            return await bot.send_photo(chat_id, photo, caption=(text or "")[:1000],
                                        reply_markup=markup)
        return await bot.send_message(chat_id, text, reply_markup=markup)

    try:
        asyncio.run_coroutine_threadsafe(_go(), loop).result(timeout=30)
        return True
    except Exception:  # noqa: BLE001
        return False


def notify_admin(text: str, markup=None, photo: str = "") -> bool:
    admin = admin_id()
    if not admin:
        return False
    return send(admin, text, markup=markup, photo=photo)


def _buttons(payment_id: int):
    from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup  # noqa: PLC0415
    kb = InlineKeyboardMarkup()
    kb.row(InlineKeyboardButton("✅ تأكيد", callback_data=f"pay:ok:{payment_id}"),
           InlineKeyboardButton("❌ إلغاء", callback_data=f"pay:no:{payment_id}"))
    return kb


def payment_card(payment_id: int) -> dict:
    """نص كارت الدفع + زرّين — مستخدم في أمر /admin وفي اللوحة."""
    import commerce  # noqa: PLC0415
    row = commerce.payment(payment_id) or {}
    if not row:
        return {"text": f"طلب دفع #{payment_id} مش موجود", "photo": ""}
    method = commerce.METHOD_LABELS.get(row.get("method") or "", row.get("method") or "—")
    text = (
        f"طلب دفع جديد #{row.get('id')}\n"
        f"الحساب: {row.get('email') or '—'}\n"
        f"تليجرام: {row.get('tg_id') or '—'}\n"
        f"المبلغ: ${float(row.get('amount_usd') or 0):g}\n"
        f"الطريقة: {method}\n"
        f"رقم/اسم المُحوِّل: {row.get('sender_ref') or '—'}\n"
        f"الحالة: {row.get('status') or '—'}\n\n"
        "مفيش أي حاجة بتتفتح غير لما تدوس تأكيد."
    )
    return {"text": text, "photo": row.get("photo_path") or row.get("photo_file_id") or "",
            "row": row}


def notify_admin_payment(payment_id: int) -> bool:
    card = payment_card(payment_id)
    if not card.get("row"):
        return False
    return notify_admin(card["text"], markup=_buttons(payment_id), photo=card["photo"])
