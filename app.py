"""غلاف webhook لبوت الذكاء الاصطناعي.

الملف الأصلي (ai_bot.py) بيفضل زي ما هو ومبيتعدلش. الغلاف ده بيعمل حاجتين بس:
  1) بيحمّل الملف الأصلي ويسجّل معالجاته في event loop مستقل.
  2) بيستقبل تحديثات تليجرام على /telegram/<secret> ويسلّمها للملف الأصلي.

المتغيرات: BOT_TOKEN، ADMIN_ID، WEBHOOK_SECRET، PUBLIC_URL، DATABASE_PATH (اختياري)
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import threading
import traceback

from flask import Flask, abort, jsonify, request
from telebot.types import Update

BASE = os.path.dirname(os.path.abspath(__file__))
SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

_spec = importlib.util.spec_from_file_location("ai_bot", os.path.join(BASE, "ai_bot.py"))
ai = importlib.util.module_from_spec(_spec)
sys.modules["ai_bot"] = ai
_spec.loader.exec_module(ai)

loop = asyncio.new_event_loop()
bot = None
_ready = threading.Event()


def _startup() -> None:
    global bot
    asyncio.set_event_loop(loop)
    try:
        bot = ai.initialize()
        loop.run_until_complete(ai.setup(ai.global_config["database"]))
        ai.register(bot)
        if PUBLIC_URL and SECRET:
            loop.run_until_complete(
                bot.set_webhook(
                    url=f"{PUBLIC_URL}/telegram/{SECRET}",
                    allowed_updates=[
                        "message",
                        "edited_message",
                        "callback_query",
                        "inline_query",
                        "chosen_inline_result",
                    ],
                )
            )
        print("[launcher] ready", flush=True)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    finally:
        _ready.set()
    loop.run_forever()


threading.Thread(target=_startup, daemon=True).start()
_ready.wait(timeout=60)

app = Flask(__name__)


@app.post("/telegram/<secret>")
def hook(secret: str):
    if not SECRET or secret != SECRET:
        abort(404)
    if bot is None:
        abort(503)
    payload = request.get_json(force=True, silent=True) or {}
    try:
        update = Update.de_json(payload, bot)
        future = asyncio.run_coroutine_threadsafe(bot.process_new_updates([update]), loop)
        future.result(timeout=110)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    return "", 200


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.get("/")
def index():
    return jsonify(
        ok=True,
        service="ai-bot",
        ready=bot is not None,
        bot_id=getattr(bot, "bot_id", None),
        admin=ai.global_config.get("admin_id"),
    )
