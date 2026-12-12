"""غلاف webhook لبوت الذكاء الاصطناعي (ai_bot.py).

الملف الأصلي مبيتعدلش. الغلاف بيعمل:
  1) يتأكد إن المكتبات المطلوبة موجودة (ولو ناقصة يحاول يثبتها) ولو فشل بيطلّع رسالة واضحة.
  2) يحمّل ai_bot.py ويسجّل معالجاته في event loop مستقل.
  3) يستقبل تحديثات تليجرام على /telegram/<secret> ويسلّمها للملف الأصلي.
  4) يعرض /healthz و/ و/stats بحالة واضحة بدل stack trace مبهم.

متغيرات: BOT_TOKEN، ADMIN_ID، WEBHOOK_SECRET، PUBLIC_URL، DATABASE_PATH (اختياري)
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import traceback

BASE = os.path.dirname(os.path.abspath(__file__))
SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

REQUIRED = [("telebot", "pyTelegramBotAPI==4.38.0"), ("aiohttp", "aiohttp>=3.9"), ("dotenv", "python-dotenv>=1.0")]

STARTUP_ERROR = ""
STATE = {"ready": False, "updates": 0, "owner_messages": 0, "last_update_id": None,
         "last_error": "", "last_update_at": None, "processing": 0, "hb": None, "loop_started": False, "last_duration": None, "last_done_at": None, "bot_id": None, "bot_username": None}


def log(msg: str) -> None:
    print(f"[launcher] {msg}", flush=True)


def _missing() -> list[str]:
    out = []
    for mod, pkg in REQUIRED:
        try:
            if importlib.util.find_spec(mod) is None:
                out.append(pkg)
        except (ImportError, ValueError):
            out.append(pkg)
    return out


def ensure_deps() -> str:
    """يرجّع رسالة خطأ واضحة، أو نص فاضي لو كل حاجة تمام."""
    missing = _missing()
    if not missing:
        return ""
    log("مكتبات ناقصة: " + ", ".join(missing) + " — بحاول أثبّتها")
    attempts = [
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", *missing],
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q",
         "--break-system-packages", *missing],
    ]
    for cmd in attempts:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except Exception as exc:  # noqa: BLE001
            log(f"محاولة تثبيت فشلت: {type(exc).__name__}: {exc}")
            continue
        if r.returncode == 0 and not _missing():
            log("تم تثبيت المكتبات الناقصة")
            return ""
        log("محاولة تثبيت لم تنجح: " + (r.stderr or r.stdout or "")[-300:])
    still = _missing()
    return ("مكتبات ناقصة ومقدرتش أثبّتها: " + ", ".join(still) +
            " — تأكد إن requirements.txt فيها السطور دي وإن الـbuild نزّلها.")


_dep_error = ensure_deps()

try:
    from flask import Flask, abort, jsonify, request
    from telebot.types import Update
except Exception as exc:  # noqa: BLE001
    log("فشل استيراد Flask/telebot: " + str(exc))
    raise

app = Flask(__name__)

loop = asyncio.new_event_loop()
bot = None
_ready = threading.Event()

if _dep_error:
    STARTUP_ERROR = _dep_error
    _ready.set()
else:
    try:
        _spec = importlib.util.spec_from_file_location("ai_bot", os.path.join(BASE, "ai_bot.py"))
        ai = importlib.util.module_from_spec(_spec)
        sys.modules["ai_bot"] = ai
        _spec.loader.exec_module(ai)
    except Exception as exc:  # noqa: BLE001
        STARTUP_ERROR = f"مش قادر أحمّل ai_bot.py: {type(exc).__name__}: {exc}"
        log(STARTUP_ERROR)
        traceback.print_exc()
        _ready.set()


def _startup() -> None:
    global bot, STARTUP_ERROR
    if STARTUP_ERROR:
        return
    asyncio.set_event_loop(loop)
    try:
        bot = ai.initialize()

        def _unsupported(name: str):
            async def _fail(*args, **kwargs):
                raise RuntimeError(name + " not supported on this host")
            return _fail

        if os.environ.get("DIAG_STUB_STREAM") == "1":
            async def _fake_stream(messages, enabled=None, **kw):
                for part in ("أهلًا ", "بك ", "يا ", "عبدو"):
                    yield part
            ai.manager.stream = _fake_stream
            log("DIAG: stream stubbed")

        for _name in ("send_message_draft", "send_rich_message_draft"):
            if hasattr(bot, _name):
                setattr(bot, _name, _unsupported(_name))
                log("disabled " + _name)
        loop.run_until_complete(ai.setup(ai.global_config["database"]))
        ai.register(bot)
        if PUBLIC_URL and SECRET:
            loop.run_until_complete(
                bot.set_webhook(
                    url=f"{PUBLIC_URL}/telegram/{SECRET}",
                    allowed_updates=["message", "edited_message", "callback_query",
                                     "inline_query", "chosen_inline_result"],
                )
            )
            log("webhook مسجّل على " + PUBLIC_URL)
        else:
            log("PUBLIC_URL أو WEBHOOK_SECRET ناقص — الويبهوك مش هيتسجّل")
        try:
            me = loop.run_until_complete(bot.get_me())
            STATE["bot_username"] = getattr(me, "username", None)
        except Exception as exc:  # noqa: BLE001
            log("مقدرتش أجيب بيانات البوت: " + str(exc))
        STATE["ready"] = True
        STATE["bot_id"] = getattr(bot, "bot_id", None)
        log(f"جاهز — bot_id={STATE['bot_id']}")
    except Exception as exc:  # noqa: BLE001
        STARTUP_ERROR = f"البوت وقع وهو بيقوم: {type(exc).__name__}: {exc}"
        STATE["last_error"] = STARTUP_ERROR
        log(STARTUP_ERROR)
        traceback.print_exc()
    finally:
        _ready.set()
    async def _heartbeat() -> None:
        while True:
            STATE["hb"] = int(time.time())
            await asyncio.sleep(1)

    loop.create_task(_heartbeat())
    STATE["loop_started"] = True
    log("loop.run_forever() starting")
    loop.run_forever()


if not STARTUP_ERROR:
    threading.Thread(target=_startup, daemon=True).start()
    _ready.wait(timeout=90)


@app.post("/telegram/<secret>")
def hook(secret: str):
    if not SECRET or secret != SECRET:
        abort(404)
    if bot is None:
        return jsonify(ok=False, error=STARTUP_ERROR or "البوت لسه بيقوم"), 503
    payload = request.get_json(force=True, silent=True) or {}
    msg = payload.get("message") or {}
    STATE["updates"] += 1
    STATE["last_update_id"] = payload.get("update_id")
    STATE["last_update_at"] = int(time.time())
    if (msg.get("from") or {}).get("id") == ai.global_config.get("admin_id"):
        STATE["owner_messages"] += 1

    def work() -> None:
        started = time.time()
        try:
            update = Update.de_json(payload)
        except TypeError:
            update = Update.de_json(payload, bot)
        try:
            future = asyncio.run_coroutine_threadsafe(bot.process_new_updates([update]), loop)
            future.result(timeout=600)
            STATE["last_duration"] = round(time.time() - started, 1)
            STATE["last_done_at"] = int(time.time())
        except Exception as exc:  # noqa: BLE001
            STATE["last_error"] = f"{type(exc).__name__}: {exc}"
            STATE["last_duration"] = round(time.time() - started, 1)
            log("خطأ في معالجة تحديث: " + STATE["last_error"])
            traceback.print_exc()
        finally:
            STATE["processing"] = max(0, STATE["processing"] - 1)

    STATE["processing"] += 1
    threading.Thread(target=work, daemon=True).start()
    return "", 200


@app.get("/healthz")
def healthz():
    ok = bool(STATE["ready"]) and not STARTUP_ERROR
    body = {"ok": ok, "ready": STATE["ready"]}
    if STARTUP_ERROR:
        body["error"] = STARTUP_ERROR
    return jsonify(body), (200 if ok else 503)


async def _dump_tasks():
    out = []
    for task in asyncio.all_tasks():
        stack = []
        for frame in task.get_stack():
            stack.append(f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_lineno} {frame.f_code.co_name}")
        out.append({"task": str(task)[:120], "done": task.done(), "stack": stack[-6:]})
    return out


@app.get("/debug-tasks")
def debug_tasks():
    if not SECRET or request.headers.get("X-Debug-Key") != SECRET:
        abort(403)
    try:
        out = asyncio.run_coroutine_threadsafe(_dump_tasks(), loop).result(timeout=15)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}")
    return jsonify(ok=True, count=len(out), tasks=out)


@app.get("/stats")
def stats():
    return jsonify(STATE)


@app.get("/")
def index():
    return jsonify(
        ok=bool(STATE["ready"]) and not STARTUP_ERROR,
        service="ai-bot",
        bot_id=STATE["bot_id"],
        bot_username=STATE["bot_username"],
        ready=STATE["ready"],
        admin=(ai.global_config.get("admin_id") if not STARTUP_ERROR else None),
        public_url=PUBLIC_URL or None,
        webhook_configured=bool(PUBLIC_URL and SECRET),
        error=STARTUP_ERROR or None,
        stats={k: STATE[k] for k in ("updates", "owner_messages", "last_update_id", "last_error")},
    )
