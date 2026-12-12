"""غلاف webhook لبوت الذكاء الاصطناعي (ai_bot.py).

الملف الأصلي مبيتعدلش. الغلاف بيعمل:
  1) يتأكد إن المكتبات المطلوبة موجودة (ولو ناقصة يحاول يثبتها) ولو فشل بيطلّع رسالة واضحة.
  2) يحمّل ai_bot.py ويسجّل معالجاته في event loop مستقل — بيبدأ كسول جوه عملية الخدمة
     نفسها، عشان يشتغل صح حتى لو gunicorn بيعمل fork بعد الاستيراد.
  3) يستقبل تحديثات تليجرام على /telegram/<secret> ويشتغل في الخلفية ويرجّع 200 فورًا.
  4) /healthz و/ و/stats و/debug-tasks بحالة واضحة بدل stack trace مبهم.

متغيرات: BOT_TOKEN، ADMIN_ID، WEBHOOK_SECRET، PUBLIC_URL، DATABASE_PATH (اختياري)
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import subprocess
import sys
import threading
import time
import traceback

from flask import Flask, abort, jsonify, request

BASE = os.path.dirname(os.path.abspath(__file__))
SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

REQUIRED = [("telebot", "pyTelegramBotAPI==4.38.0"), ("aiohttp", "aiohttp>=3.9"),
            ("dotenv", "python-dotenv>=1.0")]

STATE = {
    "ready": False, "updates": 0, "owner_messages": 0, "processing": 0,
    "last_update_id": None, "last_error": "", "last_update_at": None,
    "last_duration": None, "last_done_at": None, "hb": None,
    "bot_id": None, "bot_username": None, "pid": None, "loop_thread": None,
}

_holder: dict = {"loop": None, "bot": None, "ai": None, "error": "", "thread": None,
                 "pid": None, "ready": threading.Event()}
_boot_lock = threading.Lock()


def log(msg: str) -> None:
    print(f"[launcher pid={os.getpid()}] {msg}", flush=True)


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
    missing = _missing()
    if not missing:
        return ""
    log("مكتبات ناقصة: " + ", ".join(missing) + " — بحاول أثبّتها")
    for extra in ([], ["--break-system-packages"]):
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", *extra, *missing]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except Exception as exc:  # noqa: BLE001
            log(f"محاولة تثبيت فشلت: {type(exc).__name__}: {exc}")
            continue
        if res.returncode == 0 and not _missing():
            log("تم تثبيت المكتبات الناقصة")
            return ""
        log("محاولة تثبيت لم تنجح: " + (res.stderr or res.stdout or "")[-300:])
    return ("مكتبات ناقصة ومقدرتش أثبّتها: " + ", ".join(_missing()) +
            " — تأكد إن requirements.txt فيها السطور دي وإن الـbuild نزّلها.")


def _import_bot_module():
    spec = importlib.util.spec_from_file_location("ai_bot", os.path.join(BASE, "ai_bot.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["ai_bot"] = module
    spec.loader.exec_module(module)
    return module


def _boot() -> None:
    """يتشغّل في thread جوه عملية الخدمة: يعمل loop جديد + بوت + يحمّل الملف الأصلي."""
    loop = asyncio.new_event_loop()
    _holder["loop"] = loop
    asyncio.set_event_loop(loop)
    try:
        _holder["ai"] = _import_bot_module()
        ai = _holder["ai"]
        bot = ai.initialize()
        _holder["bot"] = bot

        # توافق: واجهات الـdrafts الجديدة مش موثوقة هنا، بنعطّلها عشان الملف يرجع
        # لطريقة الرسالة العادية بدل ما يعلّق.
        def _unsupported(name: str):
            async def _fail(*args, **kwargs):
                raise RuntimeError(name + " not supported on this host")
            return _fail

        for name in ("send_message_draft", "send_rich_message_draft"):
            if hasattr(bot, name):
                setattr(bot, name, _unsupported(name))
                log("disabled " + name)

        loop.run_until_complete(ai.setup(ai.global_config["database"]))
        ai.register(bot)

        if PUBLIC_URL and SECRET:
            loop.run_until_complete(bot.set_webhook(
                url=f"{PUBLIC_URL}/telegram/{SECRET}",
                allowed_updates=["message", "edited_message", "callback_query",
                                 "inline_query", "chosen_inline_result"],
            ))
            log("webhook مسجّل على " + PUBLIC_URL)
        else:
            log("PUBLIC_URL أو WEBHOOK_SECRET ناقص — الويبهوك مش هيتسجّل")

        try:
            me = loop.run_until_complete(bot.get_me())
            STATE["bot_username"] = getattr(me, "username", None)
        except Exception as exc:  # noqa: BLE001
            log("مقدرتش أجيب بيانات البوت: " + str(exc))

        STATE["bot_id"] = getattr(bot, "bot_id", None)
        STATE["ready"] = True
        log(f"جاهز — bot_id={STATE['bot_id']}")

        async def _heartbeat() -> None:
            while True:
                STATE["hb"] = int(time.time())
                await asyncio.sleep(1)

        loop.create_task(_heartbeat())
        log("loop.run_forever() starting")
    except Exception as exc:  # noqa: BLE001
        _holder["error"] = f"{type(exc).__name__}: {exc}"
        STATE["last_error"] = _holder["error"]
        log("فشل الإقلاع: " + _holder["error"])
        traceback.print_exc()
        _holder["ready"].set()
        return
    _holder["ready"].set()
    loop.run_forever()


def ensure_booted() -> None:
    """يضمن إن الـloop شغال جوه العملية الحالية (بعد أي fork)."""
    pid = os.getpid()
    with _boot_lock:
        thread = _holder["thread"]
        if _holder["pid"] == pid and thread is not None and thread.is_alive() and STATE["hb"]:
            return
        _holder["pid"] = pid
        STATE["pid"] = pid
        STATE["hb"] = None
        _holder["ready"] = threading.Event()
        thread = threading.Thread(target=_boot, name="ai-bot-loop", daemon=True)
        _holder["thread"] = thread
        thread.start()
    _holder["ready"].wait(timeout=90)


app = Flask(__name__)


@app.before_request
def _ensure():
    ensure_booted()


@app.post("/telegram/<secret>")
def hook(secret: str):
    if not SECRET or secret != SECRET:
        abort(404)
    bot = _holder["bot"]
    if bot is None:
        return jsonify(ok=False, error=_holder["error"] or "البوت لسه بيقوم"), 503
    payload = request.get_json(force=True, silent=True) or {}
    msg = payload.get("message") or {}
    ai = _holder["ai"]
    STATE["updates"] += 1
    STATE["last_update_id"] = payload.get("update_id")
    STATE["last_update_at"] = int(time.time())
    if (msg.get("from") or {}).get("id") == ai.global_config.get("admin_id"):
        STATE["owner_messages"] += 1

    def work() -> None:
        started = time.time()
        try:
            try:
                update = ai.Update.de_json(payload) if hasattr(ai, "Update") else None
            except Exception:  # noqa: BLE001
                update = None
            if update is None:
                from telebot.types import Update
                try:
                    update = Update.de_json(payload)
                except TypeError:
                    update = Update.de_json(payload, bot)
            loop = _holder["loop"]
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
    ok = bool(STATE["ready"]) and not _holder["error"]
    body = {"ok": ok, "ready": STATE["ready"], "pid": STATE["pid"]}
    if _holder["error"]:
        body["error"] = _holder["error"]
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
    loop = _holder["loop"]
    if loop is None:
        return jsonify(ok=False, error="مفيش loop")
    try:
        out = asyncio.run_coroutine_threadsafe(_dump_tasks(), loop).result(timeout=10)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}")
    return jsonify(ok=True, count=len(out), tasks=out)


@app.get("/stats")
def stats():
    return jsonify(STATE)


@app.get("/")
def index():
    ai = _holder["ai"]
    return jsonify(
        ok=bool(STATE["ready"]) and not _holder["error"],
        service="ai-bot",
        bot_id=STATE["bot_id"],
        bot_username=STATE["bot_username"],
        ready=STATE["ready"],
        admin=(ai.global_config.get("admin_id") if ai else None),
        public_url=PUBLIC_URL or None,
        webhook_configured=bool(PUBLIC_URL and SECRET),
        error=_holder["error"] or None,
        stats={k: STATE[k] for k in ("updates", "owner_messages", "last_update_id",
                                     "last_error", "processing", "hb")},
    )
