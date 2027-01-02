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
import tempfile
import threading
import time
import traceback
import json
import re
import secrets
import urllib.parse
import urllib.error
import urllib.request
import hmac
import signal
import sqlite3
import base64
import ipaddress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from functools import wraps

try:  # سلسلة الفيديو المجانية: بوابة حصة صريحة قبل أي طابور
    import free_chain  # noqa: F401
except Exception:  # noqa: BLE001
    free_chain = None

import onboard_boot  # noqa: E402  (يسجّل صفحات الأونبوردنج)
import appbuild  # noqa: E402  — صفحات التطبيقات المولّدة /a/<slug>
import videomake  # noqa: E402  — ملفات الفيديو /v/<name>

from werkzeug.exceptions import HTTPException  # noqa: E402
from flask import (Flask, abort, jsonify, request, send_file, redirect, session,
                   render_template_string, Response)

BASE = os.path.dirname(os.path.abspath(__file__))

import publish_queue as pq  # noqa: E402  — طابور النشر (stdlib بس)

PUBLISH_QUEUE_PATH = os.environ.get("PUBLISH_QUEUE_PATH", "/tmp/publish_queue.json")
SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

REQUIRED = [("telebot", "pyTelegramBotAPI>=4.20"), ("aiohttp", "aiohttp>=3.9"),
            ("dotenv", "python-dotenv>=1.0"), ("edge_tts", "edge-tts>=7.0")]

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
    text = f"[launcher pid={os.getpid()}] {msg}"
    print(text, flush=True)
    try:  # كمان في السجل الداخلي اللي بيتقرا من /api/selftest/log
        import logging as _lg  # noqa: PLC0415
        _lg.getLogger("app").info(text)
    except Exception:  # noqa: BLE001
        pass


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
    # الملف اللي بيتحمّل فعلاً: ai_bot_final.py، ولو مش موجود نرجع لـai_bot.py
    target = ""
    for _name in ("ai_bot_final2.py", "ai_bot_final.py", "ai_bot.py"):
        _cand = os.path.join(BASE, _name)
        if os.path.exists(_cand):
            target = _cand
            break
    if not target:
        target = os.path.join(BASE, "ai_bot.py")
    spec = importlib.util.spec_from_file_location("ai_bot", target)
    module = importlib.util.module_from_spec(spec)
    sys.modules["ai_bot"] = module
    spec.loader.exec_module(module)
    return module


PROACTIVE_KEY = "proactive_state"
# أنواع التحديثات اللي الويبهوك بيستقبلها — لازم my_chat_member عشان تعريف البوت في القناة
ALLOWED_UPDATES = ["message", "edited_message", "callback_query",
                   "inline_query", "chosen_inline_result",
                   "my_chat_member", "chat_member"]
QUIET_FROM, QUIET_TO = 1, 9            # مفيش رسايل من ١ بعد نص الليل لحد ٩ الصبح
PROACTIVE_EVERY = 3 * 3600             # كل ٣ ساعات

PROACTIVE_LINES = [
    "عامل إيه النهاردة؟",
    "إيه أخبارك، يومك ماشي إزاي؟",
    "الدنيا عندك عاملة إيه؟",
    "في حاجة جديدة حصلت معاك؟",
    "إيه آخر حاجة عملتها النهاردة؟",
    "إيه رأيك في يومك؟",
    "صاحي ولا لسه بتفوق؟",
]
ABSENCE_LINES = [
    "وحشتني والله، إيه أخبارك؟",
    "بقالك فترة مختفي، كله تمام؟",
    "فينك يا راجل، عاملة إيه؟",
]


def _user_stamp(user) -> float:
    raw = getattr(user, "updated_at", None)
    if not raw:
        return 0.0
    try:
        when = datetime.fromisoformat(str(raw))
    except Exception:  # noqa: BLE001
        return 0.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


async def _proactive(bot, ai) -> None:
    """رسالة طبيعية كل ٣ ساعات، بأسلوب مختلف، ومن غير إزعاج بالليل."""
    import json
    import random
    import zoneinfo
    tz = zoneinfo.ZoneInfo("Africa/Cairo")
    log("proactive task started")
    while True:
        try:
            now = datetime.now(tz)
            if QUIET_FROM <= now.hour < QUIET_TO:
                await asyncio.sleep(300)
                continue
            row = await ai.KeyValue.get(key=PROACTIVE_KEY)
            state: dict = {}
            if row is not None and row.value:
                try:
                    state = json.loads(row.value)
                except Exception:  # noqa: BLE001
                    state = {}
            users = await ai.User.filter()
            sent = 0
            changed = False
            for user in users:
                if getattr(user, "is_banned", 0):
                    continue
                key = str(user.id)
                info = state.get(key) or {}
                if int(info.get("dead") or 0) >= 2:
                    continue
                if time.time() - float(info.get("ts") or 0) < PROACTIVE_EVERY:
                    continue
                idle_hours = (time.time() - _user_stamp(user)) / 3600 if _user_stamp(user) else 99
                pool = ABSENCE_LINES if idle_hours >= 12 else PROACTIVE_LINES
                options = [line for line in pool if line != info.get("last_text")] or pool
                pick = random.choice(options)
                try:
                    await bot.send_message(user.id, pick)
                    sent += 1
                    state[key] = {"ts": time.time(), "last_text": pick}
                    changed = True
                except Exception as exc:  # noqa: BLE001
                    log(f"proactive skipped {user.id}: {type(exc).__name__}")
                    dead = int(info.get("dead") or 0) + 1
                    state[key] = {"ts": time.time(), "last_text": info.get("last_text") or "",
                                  "dead": dead}
                    changed = True
                await asyncio.sleep(0.1)
            if changed:
                value = json.dumps(state, ensure_ascii=False)
                if row is None:
                    await ai.KeyValue.create(key=PROACTIVE_KEY, value=value)
                else:
                    row.value = value
                    await row.save()
            if sent:
                log(f"proactive sent={sent}")
        except Exception as exc:  # noqa: BLE001
            log("proactive error: " + f"{type(exc).__name__}: {exc}")
        await asyncio.sleep(300)


CRITICAL_ENV = ("BOT_TOKEN", "ADMIN_ID", "WEBHOOK_SECRET", "PUBLIC_URL",
                "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN")


def env_report() -> dict:
    return {name: bool(os.environ.get(name, "").strip()) for name in CRITICAL_ENV}


def _alert_admin(bot, text: str) -> None:
    """تنبيه للمالك في تليجرام — بأقصى محاولة واحدة، ومن غير ما يوقف أي حاجة."""
    admin = os.environ.get("ADMIN_ID", "").strip()
    if not bot or not admin:
        return
    try:
        bot.send_message(int(admin), text)
    except Exception as exc:  # noqa: BLE001
        log("مقدرتش أبعت تنبيه للمالك: " + str(exc))


async def _selfcheck_loop(bot) -> None:
    """فحص ذاتي كل ١٠ دقايق: المتغيرات الحرجة + صحة الويبهوك، وإصلاح تلقائي."""
    first = True
    while True:
        try:
            missing = [name for name, present in env_report().items() if not present]
            info = await bot.get_webhook_info()
            STATE["selfcheck"] = {
                "at": int(time.time()),
                "missing_env": missing,
                "webhook_url": getattr(info, "url", ""),
                "allowed_updates": list(getattr(info, "allowed_updates", None) or []),
                "pending": getattr(info, "pending_update_count", None),
                "last_error": getattr(info, "last_error_message", None),
                "last_error_at": getattr(info, "last_error_date", None),
            }
            problems = []
            if missing:
                problems.append("متغيرات ناقصة: " + ", ".join(missing))
            expected = f"{PUBLIC_URL}/telegram/{SECRET}" if (PUBLIC_URL and SECRET) else ""
            _au = list(getattr(info, "allowed_updates", None) or [])
            _hook_bad = bool(expected and getattr(info, "url", "") != expected)
            _upd_bad = bool(_au) and "my_chat_member" not in _au
            if expected and (_hook_bad or _upd_bad):
                if _hook_bad:
                    problems.append("عنوان الويبهوك مش مطابق")
                else:
                    problems.append("allowed_updates ناقصة my_chat_member")
                await bot.set_webhook(url=expected, allowed_updates=ALLOWED_UPDATES)
                log("الفحص الذاتي: أعدت تسجيل الويبهوك")
            err_at = getattr(info, "last_error_date", None) or 0
            if err_at and time.time() - err_at < 1200:
                problems.append("آخر خطأ ويبهوك: " + str(getattr(info, "last_error_message", ""))[:200])
            if problems and (first or STATE.get("selfcheck_last_alert") != problems[0]):
                STATE["selfcheck_last_alert"] = problems[0]
                _alert_admin(bot, "فحص ذاتي: " + " | ".join(problems))
                log("الفحص الذاتي: " + " | ".join(problems))
            first = False
        except Exception as exc:  # noqa: BLE001
            log("الفحص الذاتي وقع: " + str(exc))
        await asyncio.sleep(600)


async def _setup_telegram_ui(bot) -> None:
    """أوامر البوت + زرار المنيو اللي بيفتح لوحة الأدمن كـ Mini App."""
    try:
        from telebot.types import BotCommand, MenuButtonCommands  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        log(f"telegram types missing: {exc}")
        return
    try:
        await bot.set_my_commands(scope=None, language_code=None, commands=[
            BotCommand("start", "ابدأ من هنا"),
            BotCommand("admin", "لوحة الأدمن"),
        ])
        log("أوامر البوت اتسجلت")
    except Exception as exc:  # noqa: BLE001
        log(f"set_my_commands failed: {type(exc).__name__}: {exc}")
    admin = os.environ.get("ADMIN_ID", "").strip()
    try:
        import admin_panel  # noqa: PLC0415
        url = admin_panel.admin_link()
        if url and admin.isdigit():
            # ممنوع WebApp: تليجرام بيفتحه فاضي لو الدومين مش متسجل في BotFather.
            # الزرار بقى قائمة أوامر، واللينك بيتبعت من أمر /admin.
            await bot.set_chat_menu_button(chat_id=int(admin),
                                           menu_button=MenuButtonCommands())
            info = await bot.get_chat_menu_button(chat_id=int(admin))
            log(f"menu button: {getattr(info, 'type', info)}")
        else:
            log("menu button skipped: no admin link (PUBLIC_URL/ADMIN_PANEL_PASSWORD)")
    except Exception as exc:  # noqa: BLE001
        log(f"menu button failed: {type(exc).__name__}: {exc}")


def _supervise_boot() -> None:
    """حارس الإقلاع: لو الـloop وقع أو الإقلاع فشل، يرجّع تاني بمهلة متزايدة ويسجّل السبب."""
    delay = 5
    for attempt in range(1, 6):
        _holder["error"] = None
        try:
            _boot()
        except Exception as exc:  # noqa: BLE001
            _holder["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
        if not _holder.get("error") and STATE.get("ready"):
            if attempt > 1:
                log("supervisor: الإقلاع نجح في المحاولة %s" % attempt)
            return
        STATE["ready"] = False
        STATE["last_error"] = _holder.get("error") or STATE.get("last_error") or "unknown"
        log("supervisor: الإقلاع وقع (%s) — إعادة بعد %sث (محاولة %s)"
            % (STATE["last_error"][:120], delay, attempt))
        time.sleep(delay)
        delay = min(delay * 2, 60)
    log("supervisor: فشل الإقلاع 5 مرات — /healthz هيقول الحقيقة")


def _boot() -> None:
    """يتشغّل في thread جوه عملية الخدمة: يعمل loop جديد + بوت + يحمّل الملف الأصلي."""
    loop = asyncio.new_event_loop()
    _holder["loop"] = loop
    asyncio.set_event_loop(loop)
    try:
        _holder["ai"] = _import_bot_module()
        ai = _holder["ai"]
        try:
            _apply_voice_config()
        except Exception:  # noqa: BLE001
            pass
        bot = ai.initialize()
        _holder["bot"] = bot
        _install_sim_capture(bot)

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

        # تسخين كاش القنوات قبل أول مستخدم — قراءة قاعدة البيانات كانت بتاخد ١٥ ثانية
        try:
            threading.Thread(target=lambda: getattr(ai, "must_join_channels", lambda: None)(),
                             daemon=True).start()
            log("join channels cache primed")
        except Exception as exc:  # noqa: BLE001
            log(f"join prime failed: {type(exc).__name__}: {exc}")

        # تسخين الموديل والجلسة: أول رسالة بعد أي ريستارت كانت بتاخد ~١٨ ث
        def _warm_model() -> None:
            try:
                time.sleep(8)
                mgr = getattr(ai, "manager", None)
                if mgr is None:
                    return
                t0 = time.time()
                fut = asyncio.run_coroutine_threadsafe(
                    mgr.chat([{"role": "user", "content": "قول كلمة واحدة: تمام"}]), loop)
                fut.result(timeout=60)
                log("model warm-up ok in %.1fs" % (time.time() - t0))
            except Exception as exc:  # noqa: BLE001
                log("model warm-up failed: %s: %s" % (type(exc).__name__, str(exc)[:120]))

        try:
            threading.Thread(target=_warm_model, daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            log("model warm-up thread failed: %s" % type(exc).__name__)

        # لوحة الأدمن: جداول/أعمدة جديدة + نسخة احتياطية قبل أي تغيير في المخطط.
        try:
            import admin_panel  # noqa: PLC0415
            info = admin_panel.prepare()
            log("admin panel prepare: tables=" + json.dumps(info.get("new_tables") or [],
                                                            ensure_ascii=False)
                + " columns=" + json.dumps(info.get("new_columns") or [], ensure_ascii=False)
                + " counts=" + json.dumps(info.get("counts") or {}, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            log(f"admin panel prepare failed: {type(exc).__name__}: {exc}")

        # إعدادات اللوحة (موديلات/أزرار/نصوص) بتتحمّل عند الإقلاع وبتتحدث من اللوحة.
        for loader in ("load_provider_config", "load_button_config", "load_text_overrides"):
            try:
                loop.run_until_complete(getattr(ai, loader)())
            except Exception as exc:  # noqa: BLE001
                log(f"{loader} failed: {type(exc).__name__}: {exc}")

        ai.register(bot)
        try:
            ai.VIDEO_HOOK = start_video_job
            ai.PUBLISH_APPROVE = approve_publish
            log("video hook attached")
            try:
                _start_scheduler()
            except Exception as exc:  # noqa: BLE001
                log(f"scheduler start failed: {type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            log(f"video hook attach failed: {exc}")

        try:
            loop.run_until_complete(_setup_telegram_ui(bot))
        except Exception as exc:  # noqa: BLE001
            log(f"telegram ui setup failed: {type(exc).__name__}: {exc}")

        if PUBLIC_URL and SECRET:
            ok_hook = False
            for attempt in range(5):
                try:
                    loop.run_until_complete(bot.set_webhook(
                        url=f"{PUBLIC_URL}/telegram/{SECRET}",
                        allowed_updates=ALLOWED_UPDATES,
                    ))
                    ok_hook = True
                    break
                except Exception as exc:  # noqa: BLE001
                    wait = 2 * (attempt + 1)
                    log(f"set_webhook فشل (محاولة {attempt + 1}): {exc} — إعادة بعد {wait}ث")
                    time.sleep(wait)
            if ok_hook:
                log("webhook مسجّل على " + PUBLIC_URL)
            else:
                log("تحذير: set_webhook مافيش نجح — الويبهوك القديم لسه شغال")
        else:
            log("PUBLIC_URL أو WEBHOOK_SECRET ناقص — الويبهوك مش هيتسجّل")

        try:
            me = loop.run_until_complete(bot.get_me())
            STATE["bot_username"] = getattr(me, "username", None)
        except Exception as exc:  # noqa: BLE001
            log("مقدرتش أجيب بيانات البوت: " + str(exc))

        # بث لمرة واحدة عند الإقلاع (BROADCAST_ON_BOOT=1) — بيتشغّل جوه الـloop
        try:
            _ai = _holder.get("ai")
            _fn = getattr(_ai, "_boot_broadcast", None) if _ai is not None else None
            if _fn is not None:
                loop.create_task(_fn(bot))
                log("boot broadcast task queued")
        except Exception as exc:  # noqa: BLE001
            log("boot broadcast skipped: " + type(exc).__name__)

        STATE["bot_id"] = getattr(bot, "bot_id", None)
        STATE["ready"] = True
        # الإقلاع نجح: أي خطأ قديم من محاولة سابقة بيتشال عشان /healthz مايفضلش أحمر
        _holder["error"] = None
        log(f"جاهز — bot_id={STATE['bot_id']}")

        async def _heartbeat() -> None:
            while True:
                STATE["hb"] = int(time.time())
                await asyncio.sleep(1)

        loop.create_task(_heartbeat())
        loop.create_task(_proactive(bot, ai))
        loop.create_task(_selfcheck_loop(bot))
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


def _kick_boot() -> None:
    """يشغّل الإقلاع لو مش شغال — من غير ما يستنى."""
    if os.environ.get("ZAKAI_NO_BOOT", "").strip() == "1":
        return  # وضع الفحص الذاتي: من غير بوت ومن غير شبكة
    pid = os.getpid()
    with _boot_lock:
        thread = _holder["thread"]
        if _holder["pid"] == pid and thread is not None and thread.is_alive() and STATE["hb"]:
            return
        _holder["pid"] = pid
        STATE["pid"] = pid
        STATE["hb"] = None
        _holder["ready"] = threading.Event()
        thread = threading.Thread(target=_supervise_boot, name="ai-bot-loop", daemon=True)
        _holder["thread"] = thread
        thread.start()


def ensure_booted() -> None:
    """يضمن إن الـloop شغال جوه العملية الحالية (بعد أي fork)."""
    _kick_boot()
    if os.environ.get("ZAKAI_NO_BOOT", "").strip() == "1":
        return
    _holder["ready"].wait(timeout=90)


app = Flask(__name__)
API_KEY = os.environ.get("WEB_API_KEY", "").strip()
WORKSPACE = Path(os.environ.get("WORKSPACE_PATH", os.path.join(BASE, "workspace"))).resolve()
WORKSPACE.mkdir(parents=True, exist_ok=True)
OWNER_EMAIL = os.environ.get("OWNER_EMAIL", "abdomahmoud3856@gmail.com").strip().lower()
GITHUB_OAUTH_CLIENT_ID = os.environ.get("GITHUB_OAUTH_CLIENT_ID", "").strip()
GITHUB_OAUTH_CLIENT_SECRET = os.environ.get("GITHUB_OAUTH_CLIENT_SECRET", "").strip()
PUBLISH_DB = Path(os.environ.get("PUBLISH_DB_PATH", os.path.join(BASE, "publish.db"))).resolve()
META_GRAPH_API_VERSION = os.environ.get("META_GRAPH_API_VERSION", "v24.0").strip()


def session_secret() -> str:
    configured = os.environ.get("SESSION_SECRET", "").strip()
    if configured:
        return configured
    secret_file = Path(os.environ.get(
        "SESSION_SECRET_FILE", str(WORKSPACE / ".session-secret")
    )).resolve()
    try:
        return secret_file.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        candidate = secrets.token_hex(32)
        try:
            fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return secret_file.read_text(encoding="utf-8").strip()
        with os.fdopen(fd, "w", encoding="utf-8") as secret_handle:
            secret_handle.write(candidate)
        return candidate


app.secret_key = session_secret()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(PUBLIC_URL.startswith("https://")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
)

def git_environment():
    env = os.environ.copy()
    token = env.get("GITHUB_TOKEN") or env.get("GH_TOKEN")
    if token:
        credential = base64.b64encode(("x-access-token:" + token).encode("utf-8")).decode("ascii")
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraheader"
        env["GIT_CONFIG_VALUE_0"] = "AUTHORIZATION: basic " + credential
    return env


def publish_db():
    PUBLISH_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(PUBLISH_DB)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS scheduled_posts "
        "(id INTEGER PRIMARY KEY AUTOINCREMENT, targets TEXT NOT NULL, "
        "text TEXT NOT NULL, media_url TEXT, scheduled_at TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'pending', result TEXT)"
    )
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(scheduled_posts)")}
    if "claimed_at" not in columns:
        conn.execute("ALTER TABLE scheduled_posts ADD COLUMN claimed_at TEXT")
    return conn


_scheduler_lock = threading.Lock()
_scheduler_started = False


def ensure_scheduler():
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        thread = threading.Thread(target=scheduled_publish_worker, name="scheduled-publisher", daemon=True)
        thread.start()
        _scheduler_started = True


def scheduled_publish_worker():
    while True:
        try:
            conn = publish_db()
            now = datetime.now(timezone.utc).isoformat()
            stale = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            conn.execute(
                "UPDATE scheduled_posts SET status='pending',claimed_at=NULL "
                "WHERE status='processing' AND claimed_at<?",
                (stale,),
            )
            conn.commit()
            rows = conn.execute(
                "SELECT id,targets,text,media_url,scheduled_at FROM scheduled_posts "
                "WHERE status='pending' AND scheduled_at<=?",
                (now,),
            ).fetchall()
            for row in rows:
                claimed_at = datetime.now(timezone.utc).isoformat()
                claimed = conn.execute(
                    "UPDATE scheduled_posts SET status='processing',claimed_at=? "
                    "WHERE id=? AND status='pending'",
                    (claimed_at, row["id"]),
                )
                conn.commit()
                if claimed.rowcount != 1:
                    continue
                try:
                    targets = json.loads(row["targets"])
                    results = publish_to_targets(
                        row["text"], row["media_url"] or "", targets
                    )
                    succeeded = [result.get("ok") is not False for result in results.values()]
                    status = (
                        "published" if succeeded and all(succeeded)
                        else "partial" if any(succeeded)
                        else "failed"
                    )
                    conn.execute(
                        "UPDATE scheduled_posts SET status=?,result=?,claimed_at=NULL WHERE id=?",
                        (status, json.dumps(results, ensure_ascii=False), row["id"]),
                    )
                except Exception as exc:
                    conn.execute(
                        "UPDATE scheduled_posts SET status='failed',result=?,claimed_at=NULL WHERE id=?",
                        (json.dumps({"error": type(exc).__name__}, ensure_ascii=False), row["id"]),
                    )
            conn.commit()
            conn.close()
        except Exception:
            app.logger.exception("Scheduled publishing worker failed")
        time.sleep(30)


def ensure_ai():
    ai = _holder["ai"]
    if ai is not None:
        return ai
    ai = _import_bot_module()
    _holder["ai"] = ai
    return ai


def safe_project(project_id: str) -> Path | None:
    project_id = re.sub(r"[^a-zA-Z0-9_-]", "-", str(project_id)).strip("-")
    if not project_id:
        return None
    project = (WORKSPACE / project_id).resolve()
    if project.parent != WORKSPACE:
        return None
    return project


def safe_project_file(project: Path, relative: str) -> Path | None:
    relative = str(relative or "").replace("\\", "/").lstrip("/")
    if not relative or relative.startswith("../"):
        return None
    target = (project / relative).resolve()
    try:
        target.relative_to(project.resolve())
    except ValueError:
        return None
    return target


def require_api_key(view):
    @wraps(view)
    def protected(*args, **kwargs):
        if API_KEY and not is_owner():
            supplied = request.headers.get("X-API-Key", "").strip()
            if supplied != API_KEY:
                abort(401)
        return view(*args, **kwargs)
    return protected


def is_owner():
    return bool(session.get("owner"))


def require_owner(view):
    @wraps(view)
    def protected(*args, **kwargs):
        if not is_owner():
            return jsonify(ok=False, error="يجب تسجيل الدخول بحساب مالك التطبيق"), 403
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied = request.headers.get("X-CSRF-Token", "")
            expected = session.get("csrf_token", "")
            if not expected or not hmac.compare_digest(supplied, expected):
                return jsonify(ok=False, error="رمز حماية الجلسة غير صالح"), 403
        return view(*args, **kwargs)
    return protected


def github_api(path: str, token: str):
    req = urllib.request.Request(
        "https://api.github.com" + path,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-bot-owner-console",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def http_request(url: str, payload: dict | None = None, headers: dict | None = None, method: str = "POST"):
    body = None
    request_headers = dict(headers or {})
    if payload is not None:
        if request_headers.get("Content-Type") == "application/json":
            body = json.dumps(payload).encode("utf-8")
        else:
            body = urllib.parse.urlencode(payload).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    with urllib.request.urlopen(req, timeout=60) as response:
        raw = response.read().decode("utf-8")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"ok": True, "response": raw}


def is_video_url(url: str) -> bool:
    return urllib.parse.urlparse(url).path.lower().endswith((".mp4", ".mov", ".webm"))


def is_public_media_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return address.is_global


def publish_to_targets(text: str, media_url: str = "", targets: list[str] | None = None,
                       chat_id: str = "") -> dict:
    results = {}
    targets = targets or ["telegram"]

    for target in targets:
        target = str(target).strip().lower()
        try:
            if target == "telegram":
                token = os.environ.get("BOT_TOKEN", "").strip()
                chat_id = (chat_id or "").strip() or os.environ.get("TELEGRAM_CHANNEL_ID", "").strip()
                if not token or not chat_id:
                    raise RuntimeError("BOT_TOKEN أو TELEGRAM_CHANNEL_ID غير مضبوط")
                base = f"https://api.telegram.org/bot{token}"
                if media_url:
                    url = base + ("/sendVideo" if is_video_url(media_url) else "/sendPhoto")
                    key = "video" if is_video_url(media_url) else "photo"
                    results[target] = http_request(url, {"chat_id": chat_id, key: media_url, "caption": text})
                else:
                    results[target] = http_request(base + "/sendMessage", {"chat_id": chat_id, "text": text})

            elif target == "discord":
                webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
                if not webhook:
                    raise RuntimeError("DISCORD_WEBHOOK_URL غير مضبوط")
                payload = {"content": text}
                if media_url:
                    payload["embeds"] = [{"image": {"url": media_url}}]
                results[target] = http_request(webhook, payload, {"Content-Type": "application/json"})

            elif target == "slack":
                webhook = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
                if not webhook:
                    raise RuntimeError("SLACK_WEBHOOK_URL غير مضبوط")
                payload = {"text": text}
                if media_url:
                    payload["text"] = text + "\n" + media_url
                results[target] = http_request(webhook, payload, {"Content-Type": "application/json"})

            elif target == "x":
                token = os.environ.get("X_USER_ACCESS_TOKEN", "").strip()
                if not token:
                    raise RuntimeError("X_USER_ACCESS_TOKEN غير مضبوط")
                body = {"text": text}
                if media_url:
                    body["text"] = (text + "\n" + media_url).strip()
                request_body = json.dumps(body).encode("utf-8")
                req = urllib.request.Request(
                    "https://api.x.com/2/tweets",
                    data=request_body,
                    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=60) as response:
                    results[target] = json.loads(response.read().decode("utf-8"))

            elif target == "facebook":
                page_id = os.environ.get("FACEBOOK_PAGE_ID", "").strip()
                token = os.environ.get("FACEBOOK_PAGE_ACCESS_TOKEN", "").strip()
                if not page_id or not token:
                    raise RuntimeError("بيانات صفحة فيسبوك غير مضبوطة")
                payload = {"message": text, "access_token": token}
                if media_url:
                    payload["link"] = media_url
                results[target] = http_request(
                    f"https://graph.facebook.com/{META_GRAPH_API_VERSION}/{page_id}/feed", payload
                )

            elif target == "instagram":
                user_id = os.environ.get("INSTAGRAM_BUSINESS_USER_ID", "").strip()
                token = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()
                if not user_id or not token:
                    raise RuntimeError("بيانات حساب إنستغرام غير مضبوطة")
                if not media_url:
                    raise RuntimeError("نشر إنستغرام يحتاج صورة أو فيديو عامًا")
                is_video = is_video_url(media_url)
                payload = {
                    "caption": text,
                    "access_token": token,
                }
                if is_video:
                    payload["media_type"] = "REELS"
                    payload["video_url"] = media_url
                else:
                    payload["image_url"] = media_url
                creation = http_request(
                    f"https://graph.facebook.com/{META_GRAPH_API_VERSION}/{user_id}/media", payload
                )
                creation_id = str(creation.get("id") or "")
                if not creation_id:
                    raise RuntimeError("تعذر إنشاء منشور إنستغرام")
                results[target] = http_request(
                    f"https://graph.facebook.com/{META_GRAPH_API_VERSION}/{user_id}/media_publish",
                    {"creation_id": creation_id, "access_token": token},
                )

            else:
                raise RuntimeError(f"منصة غير مدعومة أو غير مضبوطة: {target}")
        except Exception as exc:
            results[target] = {"ok": False, "error": f"{type(exc).__name__}: تعذر النشر"}
    return results


@app.get("/api/auth/status")
def api_auth_status():
    csrf_token = session.setdefault("csrf_token", secrets.token_urlsafe(32))
    return jsonify(
        ok=True,
        owner=is_owner(),
        email=session.get("owner_email") if is_owner() else None,
        login=session.get("github_login") if is_owner() else None,
        csrf_token=csrf_token,
        oauth_configured=bool(GITHUB_OAUTH_CLIENT_ID and GITHUB_OAUTH_CLIENT_SECRET),
        owner_email=OWNER_EMAIL,
    )


@app.get("/api/auth/github")
def api_auth_github():
    if not GITHUB_OAUTH_CLIENT_ID:
        return jsonify(ok=False, error="GITHUB_OAUTH_CLIENT_ID غير مضبوط"), 503
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    callback = (PUBLIC_URL or request.url_root.rstrip("/")) + "/api/auth/github/callback"
    params = urllib.parse.urlencode({
        "client_id": GITHUB_OAUTH_CLIENT_ID,
        "redirect_uri": callback,
        "scope": "read:user user:email",
        "state": state,
    })
    return redirect("https://github.com/login/oauth/authorize?" + params)


@app.get("/api/auth/github/callback")
def api_auth_github_callback():
    state = request.args.get("state", "")
    expected = session.pop("oauth_state", "")
    if not expected or not hmac.compare_digest(state, expected):
        return redirect("/studio?auth=invalid-state")
    code = request.args.get("code", "").strip()
    if not code:
        return redirect("/studio?auth=cancelled")
    if not GITHUB_OAUTH_CLIENT_ID or not GITHUB_OAUTH_CLIENT_SECRET:
        return redirect("/studio?auth=not-configured")

    callback = (PUBLIC_URL or request.url_root.rstrip("/")) + "/api/auth/github/callback"
    data = urllib.parse.urlencode({
        "client_id": GITHUB_OAUTH_CLIENT_ID,
        "client_secret": GITHUB_OAUTH_CLIENT_SECRET,
        "code": code,
        "redirect_uri": callback,
    }).encode("utf-8")
    token_request = urllib.request.Request(
        "https://github.com/login/oauth/access_token",
        data=data,
        headers={"Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(token_request, timeout=20) as response:
            token_data = json.loads(response.read().decode("utf-8"))
        token = str(token_data.get("access_token") or "")
        if not token:
            return redirect("/studio?auth=token-failed")

        profile = github_api("/user", token)
        emails = github_api("/user/emails", token)
        verified_emails = {
            str(item.get("email") or "").strip().lower()
            for item in emails
            if item.get("verified")
        }
        if OWNER_EMAIL not in verified_emails:
            session.pop("owner", None)
            session.pop("owner_email", None)
            session.pop("github_login", None)
            return redirect("/studio?auth=not-owner")

        session["owner"] = True
        session["owner_email"] = OWNER_EMAIL
        session["github_login"] = str(profile.get("login") or "")
        session["csrf_token"] = secrets.token_urlsafe(32)
        session.permanent = True
        return redirect("/studio?auth=owner")
    except Exception as exc:
        app.logger.warning("GitHub OAuth failed: %s", type(exc).__name__)
        return redirect("/studio?auth=failed")


@app.post("/api/auth/logout")
def api_auth_logout():
    for key in ("owner", "owner_email", "github_login", "oauth_state", "csrf_token"):
        session.pop(key, None)
    return jsonify(ok=True)


PUBLISH_SIG_DAYS = 7


def _pub_sign(item_id: str, exp: int) -> str:
    """توقيع HMAC لرابط تنزيل عنصر من الطابور — من غير ما المفتاح نفسه يتنقل."""
    key = (os.environ.get("PUBLISH_SIGN_KEY") or SETUP_KEY or "").encode()
    return hmac.new(key, f"{item_id}:{exp}".encode(), "sha256").hexdigest()[:40]


def _pub_download_url(item_id: str, days: int = PUBLISH_SIG_DAYS) -> str:
    base = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not base:
        return ""
    exp = int(time.time()) + days * 86400
    return f"{base}/publish/file/{item_id}?sig={_pub_sign(item_id, exp)}&exp={exp}"


def _pub_sig_ok(item_id: str) -> bool:
    sig = (request.args.get("sig") or "").strip()
    exp = (request.args.get("exp") or "").strip()
    if not sig or not exp.isdigit():
        return False
    if int(exp) < int(time.time()):
        return False
    return hmac.compare_digest(sig, _pub_sign(item_id, int(exp)))


def _queue_update(item_id: str, **fields) -> None:
    """تحديث حقول سطر في الطابور (زي download_url) من غير ما نلمس منطق الموديول."""
    items = pq.store_list(PUBLISH_QUEUE_PATH)
    for item in items:
        if item.get("id") == item_id:
            item.update(fields)
            break
    path = Path(PUBLISH_QUEUE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def _tg_send(token: str, chat_id, text: str) -> None:
    """رسالة تأكيد بسيطة لعبدو — من غير أي مكتبة."""
    try:
        body = urllib.parse.urlencode({"chat_id": str(chat_id), "text": text[:900]}).encode()
        urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/sendMessage", data=body, timeout=20).read()
    except Exception:  # noqa: BLE001
        app.logger.warning("publish confirm failed")


def _publish_capture(msg: dict) -> bool:
    """فيديو من عبدو على تليجرام → طابور النشر. بيرجّع True لو اتعامل معاه."""
    if not msg:
        return False
    admin = str(os.environ.get("ADMIN_ID", "")).strip()
    sender = str((msg.get("from") or {}).get("id") or "")
    if not admin or sender != admin:
        return False
    media = msg.get("video") or msg.get("video_note")
    doc = msg.get("document") or {}
    if not media and str(doc.get("mime_type") or "").startswith("video/"):
        media = doc
    if not media:
        return False
    token = os.environ.get("BOT_TOKEN", "").strip()
    file_id = str(media.get("file_id") or "")
    if not token or not file_id:
        return False
    chat_id = (msg.get("chat") or {}).get("id") or sender
    caption = str(msg.get("caption") or "").strip()
    lines = [ln.strip() for ln in caption.splitlines() if ln.strip()]
    title = lines[0] if lines else "فيديو جديد"
    desc = "\n".join(lines[1:]) if len(lines) > 1 else ""
    local = os.path.join("/tmp", "publish_" + re.sub(r"[^A-Za-z0-9]", "", file_id)[-16:] + ".mp4")
    with open(local, "wb") as fh:
        for chunk in pq.tg_stream(token, file_id):
            fh.write(chunk)
    entry = pq.build_entry(
        file_path=local, title=title, desc=desc,
        channel=os.environ.get("PUBLISH_CHANNEL", ""), source="telegram")
    entry["file_id"] = file_id
    rec = pq.store_add(entry, PUBLISH_QUEUE_PATH)
    url = _pub_download_url(str(rec.get("id") or ""))
    if url:
        rec["download_url"] = url
        _queue_update(str(rec.get("id") or ""), download_url=url)
    log(f"publish queued {rec.get('id')} bytes={rec.get('bytes')}")
    # السطر اللي بيوصل لعبدو فيه كل حاجة وكيل النشر محتاجها — من غير أي مفتاح
    line = (f"QUEUE|id={rec.get('id')}|url={url or '(no public url)'}"
            f"|title={rec.get('title')}|channel={rec.get('channel') or '-'}")
    _tg_send(token, chat_id,
             "اتحفظ في طابور النشر ✅ — هيترفع على القناة في أقرب وقت.\n\n" + line)
    return True


@app.get("/publish/queue")
def publish_queue_list():
    """قراءة الطابور مفتوحة (عناوين بس) — وكيل النشر بيقرا من غير أي مفتاح.

    بنرجّع حقول غير حساسة بس: مفيش file_id ولا أي حاجة تخص تيليجرام.
    """
    items = pq.store_list(PUBLISH_QUEUE_PATH, request.args.get("status"))
    safe = [{key: item.get(key) for key in
             ("id", "title", "channel", "bytes", "requested_at", "status", "download_url")}
            for item in items]
    return jsonify(ok=True, count=len(safe), items=safe)


@app.get("/publish/file/<item_id>")
def publish_file(item_id):
    # التنزيل متاح بمفتاح إداري أو برابط موقّع (sig+exp) — عشان وكيل النشر ينزّل لوحده
    if not _key_ok() and not _pub_sig_ok(item_id):
        abort(403)
    rec = next((i for i in pq.store_list(PUBLISH_QUEUE_PATH) if i.get("id") == item_id), None)
    if not rec:
        return jsonify(ok=False, error="not found"), 404
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        return jsonify(ok=False, error="BOT_TOKEN غير مضبوط"), 503
    return Response(pq.tg_stream(token, rec.get("file_id", "")), mimetype="video/mp4")


@app.post("/publish/mark")
def publish_mark():
    """تأكيد النشر: بمفتاح إداري أو بنفس توقيع التنزيل (sig+exp) — وكيل النشر يقفل السطر لوحده."""
    body = request.get_json(force=True, silent=True) or {}
    item_id = str(body.get("id") or request.args.get("id") or "").strip()
    if not item_id:
        return jsonify(ok=False, error="id مطلوب"), 400
    if not _key_ok() and not _pub_sig_ok(item_id):
        abort(403)
    try:
        rec = pq.store_mark(PUBLISH_QUEUE_PATH, item_id,
                            str(body.get("status") or "done"), str(body.get("url") or ""))
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 400
    return jsonify(ok=True, item=rec)


EDIT_VERBS = ("غير", "غيّر", "عدل", "عدّل", "خلي", "خلّي", "بدل", "بدّل", "زود", "زوّد")
EDIT_OBJECTS = ("اللون", "لون", "العنوان", "عنوان", "الاسم", "اسم", "القسم", "قسم", "الخط", "خط")


def _edit_fast_path(bot, ai, msg: dict) -> bool:
    """«غيّر اللون/العنوان» على آخر حاجة اتبنت — على نفس اللينك، وبتأكيد بعد الفحص."""
    text = (msg.get("text") or "").strip()
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    if not text or chat.get("type") != "private" or not frm.get("id"):
        return False
    low = text.lower()
    if not any(v in low for v in EDIT_VERBS):
        return False
    if not any(o in low for o in EDIT_OBJECTS):
        return False
    uid = int(frm["id"])
    loop = _holder["loop"]
    slug = ""
    try:
        slug = asyncio.run_coroutine_threadsafe(
            ai.ChatSetting.fetch(uid, "build:last_slug"), loop).result(timeout=20) or ""
    except Exception:  # noqa: BLE001
        slug = ""
    if not slug:
        try:
            asyncio.run_coroutine_threadsafe(
                bot.send_message(chat.get("id"),
                                 "لسه مبنيتش حاجة أعدّلها — قوللي عايز إيه وأنا أعمله."),
                loop).result(timeout=30)
        except Exception as _exc:  # noqa: BLE001
            app.logger.error("edit fast path: no-slug send failed: %s", type(_exc).__name__)
        return True
    try:
        import appbuild as _ab  # noqa: PLC0415
        ok, note, size = _ab.apply_edit(str(slug), text)
    except Exception as exc:  # noqa: BLE001
        app.logger.error("edit fast path failed: %s: %s", type(exc).__name__, str(exc)[:120])
        return False
    url = (_holder.get("public_url") or "").rstrip("/") + "/a/" + str(slug)
    if not url.startswith("http"):
        url = "https://ai-bot-xxif.onrender.com/a/" + str(slug)
    reply = ("اتعدّل على نفس اللينك: " + url) if ok else (note + " — ما اتعملش تعديل.")
    try:
        asyncio.run_coroutine_threadsafe(bot.send_message(chat.get("id"), reply), loop).result(timeout=30)
        app.logger.info("edit fast path: uid=%s slug=%s ok=%s bytes=%s", uid, slug, ok, size)
    except Exception as exc:  # noqa: BLE001
        app.logger.error("edit fast path send failed: %s", type(exc).__name__)
    return True


SHOW_WORDS = ("وريني شكله", "ورّيني شكله", "وريني الموقع", "ورّيني الموقع", "شكله ايه",
              "صورة الموقع", "وريني التطبيق", "ورّيني التطبيق")


def _show_site_fast_path(bot, ai, msg: dict) -> bool:
    """«ورّيني شكله» — يبعت صورة معاينة آخر حاجة اتبنت للمستخدم."""
    text = (msg.get("text") or "").strip()
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    if not text or chat.get("type") != "private" or not frm.get("id"):
        return False
    if text not in SHOW_WORDS:
        return False
    uid = int(frm["id"])
    loop = _holder["loop"]
    slug = ""
    try:
        slug = asyncio.run_coroutine_threadsafe(
            ai.ChatSetting.fetch(uid, "build:last_slug"), loop).result(timeout=20) or ""
    except Exception:  # noqa: BLE001
        slug = ""
    if not slug:
        try:
            asyncio.run_coroutine_threadsafe(
                bot.send_message(chat.get("id"), "لسه مبنيتش حاجة — قوللي عايز إيه وأنا أعمله."),
                loop).result(timeout=30)
        except Exception as _exc:  # noqa: BLE001
            app.logger.error("show preview: no-slug send failed: %s", type(_exc).__name__)
        return True
    app.logger.info("show preview: uid=%s slug=%r", uid, slug)
    path = ""
    try:
        import appbuild as _ab  # noqa: PLC0415
        path = _ab.preview_png(str(slug))
    except Exception as exc:  # noqa: BLE001
        app.logger.error("show preview failed: %s: %s", type(exc).__name__, str(exc)[:120])
    if not path:
        try:
            asyncio.run_coroutine_threadsafe(
                bot.send_message(chat.get("id"), "مش قادر أطلع صورته دلوقتي — جرّب تاني بعد شوية."),
                loop).result(timeout=30)
        except Exception as _exc:  # noqa: BLE001
            app.logger.error("show preview: fail-note send failed: %s", type(_exc).__name__)
        return True
    try:
        from telebot.types import InputFile  # noqa: PLC0415
        asyncio.run_coroutine_threadsafe(
            bot.send_photo(chat.get("id"), InputFile(path), caption="ده شكله دلوقتي."),
            loop).result(timeout=60)
        app.logger.info("show preview sent uid=%s slug=%s", uid, slug)
    except Exception as exc:  # noqa: BLE001
        app.logger.error("show preview send failed: %s: %s", type(exc).__name__, str(exc)[:120])
    return True


def _channel_fast_path(bot, ai, msg: dict) -> bool:
    """طلب إدارة قناة: بيرد على طول من غير موديل. True يعني اتعالج هنا."""
    text = (msg.get("text") or "").strip()
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    if not text or chat.get("type") != "private" or not frm.get("id"):
        return False
    fn = getattr(ai, "channel_request_platform", None)
    app.logger.info("fp probe: type=%r uid=%r fn=%s text=%r",
                    chat.get("type"), frm.get("id"), bool(fn), text[:40])
    if fn is None:
        return False
    plat = fn(text)
    app.logger.info("fp probe: plat=%r", plat)
    if plat is None:
        return False
    loop = _holder["loop"]
    uid = int(frm["id"])
    if plat == "telegram":
        class _Shim:
            pass
        shim = _Shim()
        shim.chat = _Shim()
        shim.chat.id = chat.get("id")
        try:
            asyncio.run_coroutine_threadsafe(
                ai.channel_setup_reply(bot, shim, uid), loop).result(timeout=60)
            app.logger.info("channel fast path: telegram setup asked uid=%s", uid)
        except Exception as _exc:  # noqa: BLE001 — التسليم نفسه مش هو المسار
            app.logger.error("channel fast path: telegram send failed: %s: %s",
                             type(_exc).__name__, str(_exc)[:160])
        return True
    label = (getattr(ai, "PLATFORM_LABEL", {}) or {}).get(plat, "القناة")
    txt = ("أيوه، بمسك قناتك على " + label + " وأنا اللي أرفع وأنشر لوحدي، "
           "مش هتلمس حاجة بعد كده.\nمحتاج ربط حسابك مرة واحدة بس.")
    try:
        link = ai.channel_link(uid)
    except Exception:  # noqa: BLE001
        link = ""
    if link:
        txt += "\nاربط من هنا (صالح ٧ أيام):\n" + link
    txt += ("\n\nوعلى تليجرام مش محتاج أي ربط: ضيفني أدمن في قناتك "
            "وابعتلي @اسم_القناة وأنا أبدأ أنشر على طول.")
    app.logger.info("channel fast path text (%s): %s", plat, txt.replace("\n", " | ")[:400])
    try:
        asyncio.run_coroutine_threadsafe(bot.send_message(chat.get("id"), txt), loop).result(timeout=60)
        app.logger.info("channel fast path: %s asked uid=%s", plat, uid)
    except Exception as _exc:  # noqa: BLE001
        app.logger.error("channel fast path: %s send failed: %s: %s",
                         plat, type(_exc).__name__, str(_exc)[:160])
    return True


@app.post("/telegram/<secret>")
def hook(secret: str):
    # ممنوع نستنى الإقلاع جوه الويبهوك: تليجرام بيعتبر الطلب فاشل بعد ~٦٠ ثانية
    # (ده كان سبب "Read timeout expired" وضياع رسايل المستخدمين).
    # بنرجّع 503 بسرعة، وتليجرام يعيد المحاولة لحد ما البوت يبقى جاهز.
    _kick_boot()
    if not SECRET or secret != SECRET:
        abort(404)
    if not STATE.get("ready"):
        return jsonify(ok=False, error="booting"), 503
    bot = _holder["bot"]
    if bot is None:
        return jsonify(ok=False, error=_holder["error"] or "البوت لسه بيقوم"), 503
    payload = request.get_json(force=True, silent=True) or {}
    msg = payload.get("message") or {}
    ai = _holder["ai"]
    # فيديو من عبدو → طابور النشر، من غير ما البوت يرد عليه
    try:
        if _publish_capture(msg):
            STATE["updates"] += 1
            return "", 200
    except Exception:  # noqa: BLE001
        app.logger.exception("publish capture failed")
    # «امسك لي قناة» — رد ثابت قبل أي هاندلر تاني: مفيش «مقدرش» ومفيش موديل
    try:
        if (_channel_fast_path(bot, ai, msg) or _show_site_fast_path(bot, ai, msg)
                or _edit_fast_path(bot, ai, msg)):
            STATE["updates"] += 1
            return "", 200
    except Exception as _exc:  # noqa: BLE001
        app.logger.error("channel fast path failed: %s: %s",
                         type(_exc).__name__, str(_exc)[:200])
        app.logger.exception("channel fast path traceback")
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
            try:  # آخر ١٠ أزمنة رد فعلية: نوع الرسالة والزمن بالثواني
                _kind = "voice" if (msg.get("voice") or msg.get("audio") or msg.get("video_note")) else "text"
                _ring = list(STATE.get("recent") or [])
                _ring.append({"kind": _kind, "sec": STATE["last_duration"],
                              "at": STATE["last_done_at"]})
                STATE["recent"] = _ring[-10:]
            except Exception:  # noqa: BLE001
                pass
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


@app.get("/api/diag")
def api_diag():
    """تشخيص سريع: أي نسخة من ai_bot بتتحمّل فعلًا؟"""
    if not _key_ok():
        abort(403)
    ai = _holder.get("ai")
    out = {"cwd": os.getcwd(), "base": str(BASE)}
    try:
        out["ai_file"] = getattr(ai, "__file__", None) if ai is not None else None
        out["has_gloss"] = bool(hasattr(ai, "gloss_translate")) if ai is not None else None
        out["has_img_prompt"] = bool(hasattr(ai, "image_prompt_en")) if ai is not None else None
        path = getattr(ai, "__file__", None) or os.path.join(str(BASE), "ai_bot.py")
        with open(path, encoding="utf-8") as fh:
            out["ai_lines"] = sum(1 for _ in fh)
        out["ai_mtime"] = os.path.getmtime(path)
        out["app_lines"] = sum(1 for _ in open(os.path.join(str(BASE), "app.py"), encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"
    try:
        out["listdir"] = sorted(os.listdir("."))[:40]
    except Exception:  # noqa: BLE001
        pass
    return jsonify(out)


@app.get("/healthz")
def healthz():
    # بنشغّل البوت من نفس الطلب عشان يشتغل بعد أي restart من غير ما حد يفتح الشات
    if not STATE["ready"] and not _holder["error"]:
        threading.Thread(target=ensure_booted, daemon=True).start()
    ok = bool(STATE["ready"]) and not _holder["error"]
    if not STATE["ready"] and not _holder["error"]:
        ok = True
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




# ===== صفحة بيانات القناة (لينك آمن — مفيش باسوردات في الشات) =====

def _data_token(user_id: int) -> str:
    raw = f"chan:{user_id}".encode()
    return hmac.new(SETUP_KEY.encode(), raw, "sha256").hexdigest()[:32]


def _data_link(user_id: int) -> str:
    base = PUBLIC_URL or ""
    return f"{base}/data/{_data_token(user_id)}?u={user_id}"


@app.get("/data/<token>")
def channel_form(token: str):
    user_id = request.args.get("u", "").strip()
    if not SETUP_KEY or not user_id.isdigit() or token != _data_token(int(user_id)):
        return ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;padding:28px'>"
                "<h3>اللينك ده مش صالح</h3><p>اطلب لينك جديد من البوت.</p></body></html>"), 404
    return render_template_string(CHANNEL_FORM_HTML, saved=request.args.get("saved") == "1")


@app.post("/data/<token>")
def channel_form_save(token: str):
    user_id = request.args.get("u", "").strip()
    if not SETUP_KEY or not user_id.isdigit() or token != _data_token(int(user_id)):
        abort(404)
    fields = {k: (request.form.get(k) or "").strip()[:300]
              for k in ("channel_name", "channel_url", "niche", "notes", "country")}
    if not fields["channel_name"]:
        return redirect(request.path + f"?u={user_id}&saved=0")
    try:
        ai = _holder.get("ai")
        loop = _holder.get("loop")
        if ai and loop:
            payload = json.dumps(fields, ensure_ascii=False)
            asyncio.run_coroutine_threadsafe(
                ai.KeyValue.put(f"channel:{user_id}", payload), loop).result(timeout=15)
            bot = _holder.get("bot")
            if bot:
                try:
                    bot.send_message(int(user_id),
                                     "البيانات وصلت ✅\nعايز محتوى إيه بالظبط؟")
                except Exception as exc:  # noqa: BLE001
                    log(f"notify after channel form failed: {exc}")
    except Exception as exc:  # noqa: BLE001
        log(f"channel form save failed: {type(exc).__name__}: {exc}")
        return ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;padding:28px'>"
                "<h3>حصلت مشكلة في الحفظ، جرّب تاني</h3></body></html>"), 502
    return redirect(request.path + f"?u={user_id}&saved=1")


CHANNEL_FORM_HTML = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>بيانات القناة — ذكية</title>
<style>
:root{--bg:#08090d;--panel:#12151d;--line:#232838;--txt:#eef1f7;--mut:#8b93a7;--acc:#6d5efc;--ok:#31d0aa}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--txt);font-family:"Segoe UI",Tahoma,system-ui,sans-serif;
 background-image:radial-gradient(700px 400px at 85% -10%,rgba(109,94,252,.22),transparent 60%);min-height:100vh}
.wrap{max-width:560px;margin:0 auto;padding:36px 20px 60px}
.badge{display:inline-flex;gap:8px;align-items:center;font-size:13px;color:var(--mut);
 border:1px solid var(--line);padding:6px 12px;border-radius:999px;background:rgba(255,255,255,.03)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 10px var(--ok)}
h1{font-size:26px;margin:18px 0 6px}
p.sub{color:var(--mut);font-size:14px;margin-bottom:22px}
label{display:block;font-size:13px;color:var(--mut);margin:16px 0 6px}
input,textarea{width:100%;background:#0d1017;border:1px solid var(--line);border-radius:12px;
 padding:12px 14px;color:var(--txt);font-family:inherit;font-size:15px}
textarea{min-height:96px;resize:vertical}
button{margin-top:24px;width:100%;border:0;border-radius:12px;padding:14px;font-size:16px;font-weight:700;
 background:linear-gradient(135deg,var(--acc),#8b7bff);color:#fff;cursor:pointer;font-family:inherit}
.note{margin-top:18px;font-size:12px;color:var(--mut);border-inline-start:2px solid var(--acc);padding-inline-start:10px}
.ok{margin-top:18px;padding:14px;border-radius:12px;background:rgba(49,208,170,.1);
 border:1px solid rgba(49,208,170,.35);color:var(--ok);font-size:14px}
</style></head><body><div class="wrap">
<span class="badge"><span class="dot"></span> لينك آمن — بياناتك مش بتظهر في تليجرام</span>
<h1>بيانات قناتك</h1>
<p class="sub">اكتب بيانات القناة اللي ذكية هيديرها. مفيش باسوردات هنا — الإذن بيتم من لينك جوجل.</p>
{% if saved %}<div class="ok">البيانات وصلت ✅ — رجع لتليجرام وكمّل مع ذكية.</div>{% endif %}
<form method="post">
  <label>اسم القناة</label>
  <input name="channel_name" required placeholder="مثال: الربح من الإنترنت">
  <label>لينك القناة</label>
  <input name="channel_url" placeholder="https://youtube.com/@...">
  <label>نوع المحتوى</label>
  <input name="niche" placeholder="مثال: شروحات ربح من الإنترنت، فيديوهات قصيرة">
  <label>البلد / الجمهور</label>
  <input name="country" placeholder="مصر">
  <label>ملاحظات لذكية</label>
  <textarea name="notes" placeholder="أسلوب الكلام، طول الفيديو، أي حاجة تحب يراعيها"></textarea>
  <button type="submit">حفظ البيانات</button>
</form>
<div class="note">البيانات بتتخزن في قاعدة بياناتك ومحدش يشوفها غيرك. تقدر تعدّلها في أي وقت من نفس اللينك.</div>
</div></body></html>"""


@app.get("/api/selfcheck")
def api_selfcheck():
    if not _key_ok():
        abort(403)
    return jsonify(ok=True, ready=STATE["ready"], pid=STATE["pid"],
                   env=env_report(), webhook=STATE.get("selfcheck"),
                   last_error=STATE.get("last_error"))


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


GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
SETUP_KEY = os.environ.get("SETUP_KEY", "").strip()

def _key_ok() -> bool:
    """المفتاح بيتقبل من header (X-Setup-Key أو Authorization: Bearer) أو من query للتوافق."""
    if not SETUP_KEY:
        return False
    supplied = (request.headers.get("X-Setup-Key") or "").strip()
    if not supplied:
        auth = (request.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
    if not supplied:
        supplied = (request.args.get("key") or "").strip()
    return bool(supplied) and hmac.compare_digest(supplied, SETUP_KEY)


# ------------------------------------------------------- إغلاق المسارات الحسّاسة
# اللي بيقدر يوصل: جلسة الأدمن (لينك البوت) أو SETUP_KEY. أي حد تاني 404.
_GUARDED_PREFIXES = ("/api/admin/", "/api/channels/", "/api/social/", "/data/",
                     "/api/backup", "/api/points/test-", "/api/admin")
_GUARDED_EXACT = {"/api/tts/key"}


@app.before_request
def _guard_sensitive_routes():
    path = request.path or ""
    if not (path in _GUARDED_EXACT or path.startswith(_GUARDED_PREFIXES)):
        return None
    try:
        if session.get("adm"):
            return None
    except Exception:  # noqa: BLE001
        pass
    try:
        if _key_ok():
            return None
    except Exception:  # noqa: BLE001
        pass
    abort(404)


def _yt_token(user_id: str) -> str:
    """توكن موقّع للينك يوتيوب بدل ما نبعت المفتاح نفسه في الشات."""
    return hmac.new(SETUP_KEY.encode(), f"yt:{user_id}".encode(), "sha256").hexdigest()[:32]


def _selfheal_db_path() -> str:
    explicit = os.environ.get("SELFHEAL_DB", "").strip()
    if explicit:
        return explicit
    try:
        import accounts  # noqa: PLC0415
        for attr in ("DB_PATH", "DB_FILE", "PATH"):
            val = getattr(accounts, attr, "")
            if isinstance(val, str) and val.endswith(".db"):
                return val
    except Exception:  # noqa: BLE001
        pass
    return ""


SELFHEAL_DB = _selfheal_db_path()


def _install_selfheal():
    """يركّب وحدة الإصلاح الذاتي المشتركة (selfheal.py) — نفس وحدة بوت الاستضافة."""
    try:
        import selfheal  # noqa: PLC0415
        try:
            llm = selfheal.gemini_llm()
        except Exception:  # noqa: BLE001
            llm = None
        return selfheal.install(
            root=os.path.dirname(os.path.abspath(__file__)),
            llm=llm,
            max_per_hour=3,
            restart=lambda: os.execv(sys.executable, [sys.executable] + sys.argv),
            healthcheck=lambda: bool(SETUP_KEY),
        )
    except Exception:  # noqa: BLE001
        return None


SELFHEAL = _install_selfheal()


def _persist_env(key: str, value: str) -> bool:
    """يحفظ المتغير في إعدادات الخدمة على Render عشان يفضل بعد أي restart."""
    if not (RENDER_API_KEY and RENDER_SERVICE_ID):
        return False
    url = f"https://api.render.com/v1/services/{RENDER_SERVICE_ID}/env-vars/{key}"
    body = json.dumps({"value": value}).encode()
    req = urllib.request.Request(
        url, data=body, method="PUT",
        headers={"Authorization": "Bearer " + RENDER_API_KEY,
                 "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
        log(f"env var {key} saved on Render")
        return True
    except Exception as exc:  # noqa: BLE001
        log(f"env var {key} save failed: {type(exc).__name__}: {exc}")
        return False


RENDER_JOBS: dict = {}


def _render_worker(job_id: str, text: str) -> None:
    import subprocess
    import time as _time
    job = RENDER_JOBS[job_id]
    started = job["started"]
    try:
        from PIL import Image, ImageDraw, ImageFont
        import arabic_reshaper
        from bidi.algorithm import get_display
        from gtts import gTTS
        import imageio_ffmpeg
        job["steps"] = {"imports": "ok"}
    except Exception as exc:  # noqa: BLE001
        job.update(status="error", error=f"imports: {type(exc).__name__}: {exc}")
        return

    shaped = get_display(arabic_reshaper.reshape(text))
    font_path = os.path.join(str(WORKSPACE), "NotoNaskhArabic.ttf")
    if not os.path.exists(font_path):
        try:
            urllib.request.urlretrieve(
                "https://github.com/google/fonts/raw/main/ofl/notonaskharabic/NotoNaskhArabic%5Bwght%5D.ttf",
                font_path)
            job["steps"]["font"] = "downloaded"
        except Exception as exc:  # noqa: BLE001
            job["steps"]["font"] = f"failed: {type(exc).__name__}"
    else:
        job["steps"]["font"] = "cached"

    png = os.path.join(str(WORKSPACE), f"frame-{job_id}.png")
    mp3 = os.path.join(str(WORKSPACE), f"voice-{job_id}.mp3")
    mp4 = os.path.join(str(WORKSPACE), f"test-{job_id}.mp4")
    try:
        img = Image.new("RGB", (1080, 1920), (12, 22, 44))
        draw = ImageDraw.Draw(img)
        for y in range(0, 1920, 4):
            shade = int(12 + (y / 1920) * 26)
            draw.line([(0, y), (1080, y)], fill=(shade, shade + 8, shade + 28))
        try:
            font = ImageFont.truetype(font_path, 68)
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        draw.multiline_text((90, 860), shaped, font=font, fill=(240, 246, 255), spacing=18)
        img.save(png)
        job["steps"]["image"] = "ok"
    except Exception as exc:  # noqa: BLE001
        job.update(status="error", error=f"image: {type(exc).__name__}: {exc}")
        return

    try:
        gTTS(text=text, lang="ar").save(mp3)
        job["steps"]["tts"] = "ok"
    except Exception as exc:  # noqa: BLE001
        job.update(status="error", error=f"tts: {type(exc).__name__}: {exc}")
        return

    try:
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        job["ffmpeg"] = subprocess.run([ff, "-version"], capture_output=True, text=True,
                                       timeout=30).stdout.splitlines()[0][:110]
        cmd = [ff, "-y", "-loop", "1", "-i", png, "-i", mp3, "-t", "15",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
               "-r", "25", "-vf", "scale=1080:1920", "-c:a", "aac", "-shortest", mp4]
        run = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        if run.returncode != 0:
            job.update(status="error", error="ffmpeg: " + (run.stderr or "")[-1500:])
            return
        job["steps"]["video"] = "ok"
        job["bytes"] = os.path.getsize(mp4)
        job["mb"] = round(job["bytes"] / 1048576, 2)
    except Exception as exc:  # noqa: BLE001
        job.update(status="error", error=f"ffmpeg: {type(exc).__name__}: {exc}")
        return

    for path in [mp3, listfile] + scenes:
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:  # noqa: BLE001
            pass
    job["render_seconds"] = round(_time.time() - started, 1)
    job["status"] = "done"
    _queue_persist()




# ===== بايبلاين الفيديو (سكربت → صور مولّدة → صوت → فيديو → إرسال للمالك) =====

VIDEO_JOBS: dict = {}
GEMINI_MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GOOGLE_KEY = os.environ.get("GOOGLE_API_KEY", "").strip()
IMAGE_MODELS = ("gemini-2.5-flash-image", "gemini-2.5-flash-image-preview",
                "gemini-3-pro-image-preview", "gemini-2.0-flash-preview-image-generation")


def _log_job(kind: str, title: str, status: str, detail: str = "", link: str = "",
             user_id: int | None = None) -> None:
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if not ai or not loop:        return
    try:
        admin = int(os.environ.get("ADMIN_ID", "0") or 0)
    except Exception:  # noqa: BLE001
        admin = 0
    if user_id is not None:
        admin = int(user_id)  # كل جوب بيتسجل لصاحبه
    try:
        fut = asyncio.run_coroutine_threadsafe(            ai.Job.log(kind=kind, title=title, status=status,
                       detail=detail[:900], link=link or None, user_id=admin),
            loop)
        fut.result(timeout=20)
    except Exception as exc:  # noqa: BLE001
        log(f"job log failed: {type(exc).__name__}: {exc}")


def _api_post(url: str, payload: dict, timeout: int = 90) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode() or "{}")


SCRIPT_MODELS = ("gemini-3-flash-preview", "gemini-3.1-flash-lite", GEMINI_MODEL_NAME)
# اتشالوا: gemini-flash-latest (TimeoutError 60s)، gemini-2.5-flash وgemini-2.5-flash-lite (404)


def _gemini_script(topic: str, hint: str = "", target: int | None = None) -> str:
    if not GOOGLE_KEY:
        return topic
    extra = (f"\nنوع المحتوى: {hint}" if hint else "")
    seconds = int(target or 20)
    words = max(25, int(seconds * 2.2))
    prompt = ("اكتب سكربت فيديو قصير جدًا (%d ثانية كلام، حوالي %d كلمة) بالمصري الطبيعي "
              "عن الموضوع ده، من غير مقدمات ولا عناوين ولا إيموجي. "
              "كل جملة قصيرة ٧-٩ كلمات وكل جملة في سطر لوحدها. الكلام بس." % (seconds, words)
              + extra + "\nالموضوع: " + topic)
    for model in SCRIPT_MODELS:
        if not model:
            continue
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{model}:generateContent?key={GOOGLE_KEY}")
        try:
            data = _api_post(url, {"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
            parts = data["candidates"][0]["content"]["parts"]
            text = " ".join(p.get("text", "") for p in parts if p.get("text")).strip()
            if text and len(text) > 15:
                log(f"script model ok: {model}")
                return text
        except Exception as exc:  # noqa: BLE001
            log(f"script model {model} failed: {type(exc).__name__}: {str(exc)[:120]}")
    return topic


def _gen_image(prompt: str, path: str) -> str:
    """صورة مولّدة من Gemini. بترجّع اسم الموديل اللي نجح، أو فاضي لو كلهم فشلوا."""
    if not GOOGLE_KEY:
        return ""
    for model in IMAGE_MODELS:
        try:
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                   f"{model}:generateContent?key={GOOGLE_KEY}")
            payload = {"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}
            data = _api_post(url, payload, timeout=120)
            parts = data["candidates"][0]["content"]["parts"]
            for part in parts:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    with open(path, "wb") as fh:
                        fh.write(base64.b64decode(inline["data"]))
                    return model
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)[:160]
            try:
                body = exc.read().decode()  # type: ignore[attr-defined]
                detail = body[:400]
            except Exception:  # noqa: BLE001
                pass
            log(f"image model {model} failed: {type(exc).__name__}: {detail}")
    return ""


POLLINATIONS_URL = ("https://image.pollinations.ai/prompt/{prompt}"
                    "?width=720&height=1280&nologo=true&model=flux&seed={seed}")


def _pollinations_image(prompt: str, path: str, seed: int = 7) -> bool:
    """صورة مولّدة مجانية من Pollinations — بترجع True لو الملف اتكتب صح."""
    import urllib.parse as _up
    url = POLLINATIONS_URL.format(prompt=_up.quote(prompt[:400]), seed=seed)
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 zakai"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = resp.read()
            if len(data) > 20000 and (data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")):
                with open(path, "wb") as fh:
                    fh.write(data)
                return True
            log(f"pollinations attempt {attempt + 1}: غير صورة ({len(data)} bytes) {data[:120]!r}")
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)[:160]
            try:
                detail = exc.read().decode()[:200]  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            log(f"pollinations attempt {attempt + 1} failed: {type(exc).__name__}: {detail}")
        time.sleep(3)
    return False


def _pillow_scene(path: str, title: str, index: int, font_path: str) -> None:
    """مشهد ليلي مرسوم بالكود: سما متدرجة، نجوم، هلال، ظل جامع أو كثبان، والفينيت والنص."""
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    import math as _m
    import random as _rnd
    W, H = 720, 1280
    skies = [((10, 16, 44), (58, 34, 58), (150, 150)), ((14, 22, 52), (96, 52, 44), (430, 150)),
             ((8, 10, 26), (28, 22, 52), (140, 140)), ((12, 26, 46), (72, 40, 62), (520, 120))]
    top, bot, glow = skies[index % len(skies)]
    img = Image.new("RGB", (W, H), top)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))
    halo = Image.new("RGB", (W, H), (0, 0, 0))
    hd = ImageDraw.Draw(halo)
    for r in range(430, 0, -8):
        a = int(52 * (1 - r / 430) ** 1.7)
        hd.ellipse([glow[0] - r, glow[1] - r, glow[0] + r, glow[1] + r],
                   fill=(int(a * 2.2), int(a * 1.9), int(a * 1.1)))
    from PIL import ImageChops
    img = ImageChops.add(img, halo)
    d = ImageDraw.Draw(img)
    rnd = _rnd.Random(index * 17 + 5)
    for _ in range(150):
        x, y = rnd.randint(0, W), rnd.randint(0, int(H * 0.62))
        r = rnd.choice([1, 1, 1, 2])
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255))
    mr = 68
    mask = Image.new("L", (W, H), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse([glow[0] - mr, glow[1] - mr, glow[0] + mr, glow[1] + mr], fill=255)
    md.ellipse([glow[0] - mr + int(mr * 0.52), glow[1] - mr - int(mr * 0.20),
                glow[0] + mr + int(mr * 0.92), glow[1] + mr - int(mr * 0.20)], fill=0)
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    moon_layer = Image.new("RGB", (W, H), (250, 246, 226))
    img = Image.composite(moon_layer, img, mask)
    d = ImageDraw.Draw(img)
    dark = (6, 8, 16)
    y0 = int(H * (0.70 + (index % 3) * 0.02))
    d.rectangle([0, y0, W, H], fill=dark)
    if index % 2 == 0:
        for cx, sc in [(170, 1.0), (420, 0.78), (590, 0.6)]:
            dw, dh = int(128 * sc), int(104 * sc)
            d.ellipse([cx - dw // 2, y0 - dh, cx + dw // 2, y0 + 12], fill=dark)
            d.rectangle([cx - 7, y0 - dh - 52, cx + 7, y0], fill=dark)
            d.ellipse([cx - 11, y0 - dh - 66, cx + 11, y0 - dh - 44], fill=dark)
        d.rectangle([296, y0 - 210, 310, y0], fill=dark)
        d.ellipse([290, y0 - 230, 316, y0 - 204], fill=dark)
    else:
        pts = [(0, y0)]
        for x in range(0, W + 40, 40):
            pts.append((x, y0 - int(46 + 66 * abs(_m.sin(x / 118.0)))))
        pts += [(W, H), (0, H)]
        d.polygon(pts, fill=dark)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse([-W * 0.25, -H * 0.15, W * 1.25, H * 1.15], fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(150))
    img = Image.composite(img, Image.new("RGB", (W, H), (0, 0, 0)), mask.point(lambda v: int(v * 0.5 + 127)))
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    for y in range(920, H):
        od.line([(0, y), (W, y)], fill=(4, 6, 12, int(210 * min(1, (y - 920) / 200))))
    img = img.convert("RGBA")
    img.alpha_composite(ov)
    img = img.convert("RGB")
    d = ImageDraw.Draw(img)
    margin = 54
    max_w = W - margin * 2
    bottom_safe = H - 90
    top_safe = 880
    clean = re.sub(r"[^\u0600-\u06FF\s]", " ", " ".join(title.split()))[:200]
    clean = " ".join(clean.split())
    words = clean.split()
    chosen = None
    for size in range(46, 23, -2):
        try:
            font = ImageFont.truetype(font_path, size)
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        lines, cur = [], ""
        for wd in words:
            probe = (cur + " " + wd).strip()
            try:
                wid = d.textlength(probe, font=font, direction="rtl")
            except Exception:  # noqa: BLE001
                wid = len(probe) * size * 0.55
            if wid <= max_w:
                cur = probe
            else:
                if cur:
                    lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
        lead = int(size * 1.42)
        block = lead * len(lines)
        if len(lines) <= 4 and bottom_safe - block >= top_safe:
            chosen = (font, lines, lead, block)
            break
    if chosen is None:
        try:
            font = ImageFont.truetype(font_path, 24)
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        chosen = (font, words[:4] or [""], 34, 34 * min(4, max(1, len(words[:4]))))
    font, lines, lead, block = chosen
    y = bottom_safe - block
    for ln in lines:
        try:
            d.text((W - margin, y), ln, font=font, fill=(244, 248, 255), anchor="ra", direction="rtl")
        except Exception:  # noqa: BLE001
            d.text((margin, y), ln, font=font, fill=(244, 248, 255))
        y += lead
    img.save(path)


CONTENT_SPECS = {
    "islamic": {"scenes": 5, "seconds": 6, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
                "rate": "-14%",
                "style": "مشهد سينمائي هادي بطابع إسلامي، زخارف خفيفة، إضاءة دافئة، بدون وجوه وبدون أي حروف أو كلام",
                "hint": "قصة دينية قصيرة بأسلوب مصري بسيط، فيها عبرة واضحة في الآخر"},
    "athkar": {"scenes": 4, "seconds": 5, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
               "rate": "-16%",
               "style": "خلفية هادية بزخارف إسلامية، سماء ونجوم، بدون وجوه وبدون حروف",
               "hint": "ذكر أو دعاء قصير بترتيب مريح، تكرار مناسب للسمع"},
    "quran": {"scenes": 4, "seconds": 7, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
              "rate": "-20%",
              "style": "مسجد هادي، نور خافت، مصحف مفتوح، سكينة، بدون وجوه وبدون حروف",
              "hint": "آية قصيرة + معنى مبسط بالعامية، بنبرة خشوع"},
    "football": {"scenes": 5, "seconds": 4, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
                 "rate": "-6%",
                 "style": "ملعب كورة ليلي، أضواء استاد، كرة في المقدمة، حركة وطاقة، بدون وجوه وبدون حروف",
                 "hint": "تحليل كورة سريع ومتحمس بأسلوب مصري، رأي واضح في الآخر"},
    "horror": {"scenes": 6, "seconds": 4, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
               "rate": "-18%",
               "style": "حكايات زمان، بيت قديم مصري، إضاءة خافتة، غموض وضباب، بدون وجوه وبدون حروف",
               "hint": "حكاية رعب مصرية من حكايات زمان، تشويق وسرد هادي، نهاية مفتوحة"},
    "manners": {"scenes": 4, "seconds": 5, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
                "rate": "-12%",
                "style": "مشهد يومي مصري دافي، شمس هادية، تفاصيل بسيطة، بدون وجوه وبدون حروف",
                "hint": "موقف بسيط عن حسن التعامل والذوق، درس عملي قصير"},
    "animals": {"scenes": 4, "seconds": 5, "size": "720:1280", "voice": "ar-EG-ShakirNeural",
                "rate": "-12%",
                "style": "حيوانات أليفة في مشهد دافي، ضوء طبيعي، لقطة قريبة، بدون وجوه بشرية وبدون حروف",
                "hint": "قصة قصيرة عن الطيبة والرحمة بالحيوان، تأثير عاطفي هادي"},
}


def _content_spec(kind: str | None) -> dict:
    return CONTENT_SPECS.get(kind or "", CONTENT_SPECS["islamic"])


def approve_publish(chat_id: int) -> str:
    """بينشر الفيديو اللي المستخدم وافق عليه. بيرجّع رسالة نصية للرد على المستخدم."""
    record = _kv_json_get(f"approve:{chat_id}")
    if not record:
        return "مفيش فيديو مستني موافقتك دلوقتي."
    caption = record.get("caption") or record.get("description") or ""
    file_path = record.get("file") or ""
    try:
        media_url = ""
        if file_path and os.path.exists(file_path):
            media_url = f"{PUBLIC_URL}/api/video/file?id={record.get('job_id', '')}"
        results = publish_to_targets(caption, media_url, None)
    except Exception as exc:  # noqa: BLE001
        log(f"approve publish failed: {type(exc).__name__}: {exc}")
        return f"النشر فشل: {type(exc).__name__}"
    _kv_json_put(f"approve:{chat_id}", {})
    ok = [k for k, v in (results or {}).items() if v]
    if ok:
        return "اتنشر على: " + ", ".join(ok)
    return ("مش قادر أنشر دلوقتي — حساب يوتيوب لسه مش مربوط. "
            "افتح لينك الإذن من /connect/youtube وبعدها ابعت: انشر")


PUBLISH_APPROVE = approve_publish


def _bot_call(fn, *args, **kwargs):
    """بينادي دالة تيليجرام من thread عادي — سواء كانت async (AsyncTeleBot) أو sync."""
    loop = _holder.get("loop")
    result = fn(*args, **kwargs)
    if asyncio.iscoroutine(result):
        if loop is None:
            log("bot call skipped: no event loop")
            return None
        return asyncio.run_coroutine_threadsafe(result, loop).result(timeout=180)
    return result


def _gemini_meta(topic: str, script: str, hint: str = "") -> dict:
    """كابشن + وصف + هاشتاجات بالمصري، جاهزين للنشر على المنصات التلاتة."""
    fallback = {"caption": topic[:90], "description": (script or topic)[:400],
                "hashtags": "#ذكية #محتوى_مصري"}
    if not GOOGLE_KEY:
        return fallback
    prompt = ("انت كاتب محتوى مصري. رجّع JSON بس من غير أي كلام تاني بالشكل ده:\n"
              '{"caption": "سطر أو سطرين قصيرين مصري جذاب", '
              '"description": "٣ جمل مصري شرح للفيديو", '
              '"hashtags": "#هاشتاج #هاشتاج #هاشتاج #هاشتاج #هاشتاج"}\n'
              "الهاشتاجات مصرية ومناسبة للمنصة، من ٥ لـ٨ هاشتاجات، من غير أي حروف إنجليزية زايدة.\n"
              + (f"نوع المحتوى: {hint}\n" if hint else "")
              + f"الموضوع: {topic}\nالسكربت: {script[:600]}")
    for model in SCRIPT_MODELS:
        if not model:
            continue
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{model}:generateContent?key={GOOGLE_KEY}")
        try:
            data = _api_post(url, {"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
            parts = data["candidates"][0]["content"]["parts"]
            text = " ".join(p.get("text", "") for p in parts if p.get("text")).strip()
            start, end = text.find("{"), text.rfind("}")
            if start < 0 or end <= start:
                continue
            parsed = json.loads(text[start:end + 1])
            caption = str(parsed.get("caption") or "").strip()
            desc = str(parsed.get("description") or "").strip()
            tags = str(parsed.get("hashtags") or "").strip()
            if caption:
                return {"caption": caption[:200], "description": desc[:600],
                        "hashtags": tags[:300]}
        except Exception as exc:  # noqa: BLE001
            log(f"meta model {model} failed: {type(exc).__name__}: {str(exc)[:100]}")
    return fallback


try:
    VIDEO_JOB_LIMIT = max(360, int(os.environ.get("VIDEO_JOB_LIMIT", "900") or 900))
except Exception:  # noqa: BLE001
    VIDEO_JOB_LIMIT = 900
# أقل قيمة مسموحة ٦ دقايق — فيديو الدقيقة مايتقتلش في نص الرندر
STATE["video_job_limit"] = VIDEO_JOB_LIMIT


def _voice_gemini(text: str, path: str) -> bool:
    """صوت Gemini TTS — أسرع بكتير من edge على السيرفر (قياس: ~٢ ثانية للجملة)."""
    import base64 as _b64
    import urllib.request as _ur
    if not GOOGLE_KEY:
        return False
    for voice in ("Orus", "Kore"):
        try:
            payload = {"contents": [{"parts": [{"text": text}]}],
                       "generationConfig": {"responseModalities": ["AUDIO"],
                                            "speechConfig": {"voiceConfig": {
                                                "prebuiltVoiceConfig": {"voiceName": voice}}}}}
            req = _ur.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/"
                "gemini-2.5-flash-preview-tts:generateContent?key=" + GOOGLE_KEY,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
            with _ur.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode())
            pcm = b""
            for part in data["candidates"][0]["content"]["parts"]:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    pcm = _b64.b64decode(inline["data"])
                    break
            if len(pcm) < 2000:
                continue
            raw = path + ".pcm"
            with open(raw, "wb") as fh:
                fh.write(pcm)
            import imageio_ffmpeg
            ff = imageio_ffmpeg.get_ffmpeg_exe()
            run = subprocess.run([ff, "-v", "error", "-y", "-f", "s16le", "-ar", "24000",
                                  "-ac", "1", "-i", raw, "-c:a", "libmp3lame", "-b:a", "128k", path],
                                 capture_output=True, text=True)
            os.remove(raw)
            if run.returncode == 0 and os.path.getsize(path) > 2000:
                log(f"voice via gemini tts ({voice})")
                return True
        except Exception as exc:  # noqa: BLE001
            log(f"gemini tts {voice} failed: {type(exc).__name__}: {str(exc)[:120]}")
    return False


def _voice_gemini_named(text: str, path: str, voice: str) -> tuple[bool, str]:
    """Gemini TTS بصوت محدد. بيرجع (نجح؟, آخر خطأ)."""
    import base64 as _b64
    import urllib.error as _ue
    import urllib.request as _ur
    if not GOOGLE_KEY:
        return False, "GOOGLE_API_KEY مش مضبوط"
    payload = {"contents": [{"parts": [{"text": text}]}],
               "generationConfig": {"responseModalities": ["AUDIO"],
                                    "speechConfig": {"voiceConfig": {
                                        "prebuiltVoiceConfig": {"voiceName": voice}}}}}
    req = _ur.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-2.5-flash-preview-tts:generateContent?key=" + GOOGLE_KEY,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with _ur.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode())
    except _ue.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        return False, "HTTP %s: %s" % (exc.code, body)
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:200])
    pcm = b""
    for part in data.get("candidates", [{}])[0].get("content", {}).get("parts", []):
        inline = part.get("inlineData") or part.get("inline_data")
        if inline and inline.get("data"):
            pcm = _b64.b64decode(inline["data"])
            break
    if len(pcm) < 2000:
        return False, "رد فاضي من الموديل"
    raw = path + ".pcm"
    with open(raw, "wb") as fh:
        fh.write(pcm)
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    run = subprocess.run([ff, "-v", "error", "-y", "-f", "s16le", "-ar", "24000",
                          "-ac", "1", "-i", raw, "-c:a", "libmp3lame", "-b:a", "128k", path],
                         capture_output=True, text=True)
    try:
        os.remove(raw)
    except OSError:
        pass
    if run.returncode != 0 or os.path.getsize(path) < 2000:
        return False, "ffmpeg فشل"
    return True, ""


def _minimax_key() -> str:
    try:
        import admin_panel  # noqa: PLC0415
        return admin_panel.secret_get("tts:minimax")
    except Exception:  # noqa: BLE001
        return ""


def _minimax_call(path: str, body: dict) -> dict:
    import urllib.error as _ue
    key = _minimax_key()
    if not key:
        raise RuntimeError("مفتاح MiniMax مش محفوظ")
    req = urllib.request.Request(
        "https://api.minimax.io" + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode())
    except _ue.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError("HTTP %s: %s" % (exc.code, detail)) from exc


def minimax_voices() -> dict:
    return _minimax_call("/v1/get_voice", {"voice_type": "all"})


def _voice_minimax(text: str, path: str, voice: str) -> tuple[bool, str]:
    """MiniMax TTS (speech-02)."""
    try:
        body = {"model": "speech-02-hd", "text": text, "stream": False,
                "language_boost": "Arabic",
                "voice_setting": {"voice_id": voice or "Arabic_Serena", "speed": 1.0,
                                  "vol": 1.0, "pitch": 0},
                "audio_setting": {"sample_rate": 32000, "bitrate": 128000,
                                  "format": "mp3", "channel": 1}}
        data = _minimax_call("/v1/t2a_v2", body)
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:300])
    status = (data.get("base_resp") or {}).get("status_code", 0)
    if status not in (0, None):
        return False, "minimax %s: %s" % (status, (data.get("base_resp") or {}).get("status_msg", ""))
    hexaudio = ((data.get("data") or {}).get("audio") or "")
    if len(hexaudio) < 1000:
        return False, "رد صوتي فاضي"
    raw = bytes.fromhex(hexaudio)
    with open(path, "wb") as fh:
        fh.write(raw)
    if os.path.getsize(path) < 2000:
        return False, "ملف صغير أوي"
    return True, ""


def _provider_key(name: str) -> str:
    try:
        import admin_panel  # noqa: PLC0415
        return admin_panel.secret_get("tts:" + name)
    except Exception:  # noqa: BLE001
        return ""


# ===== Cartesia (Sonic) + Groq (Orpheus) — مزوّدين صوت سريعين =====
CARTESIA_VERSION = "2025-04-16"
CARTESIA_MODEL = "sonic-3.6"
LAST_TTS_META: dict = {}


def _cartesia_request(path: str, body=None, method: str = "POST"):
    import urllib.error as _ue
    key = _provider_key("cartesia")
    if not key:
        raise RuntimeError("مفتاح Cartesia مش محفوظ")
    headers = {"Authorization": "Bearer " + key,
               "Cartesia-Version": CARTESIA_VERSION,
               "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("https://api.cartesia.ai" + path, data=data,
                                 headers=headers, method=method)
    try:
        return urllib.request.urlopen(req, timeout=30)
    except _ue.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError("HTTP %s: %s" % (exc.code, detail)) from exc


def cartesia_voices(language: str = "ar") -> list:
    with _cartesia_request("/voices?language=" + urllib.parse.quote(language), method="GET") as resp:
        data = json.loads(resp.read().decode())
    items = data.get("data") if isinstance(data, dict) else data
    return items or []


def _voice_cartesia(text: str, path: str, voice: str, language: str = "ar") -> tuple[bool, str]:
    """Cartesia Sonic — بيرجّع mp3. بيقيس أول بايت (TTFB) والزمن الكلي."""
    t0 = time.time()
    try:
        body = {"model_id": CARTESIA_MODEL, "transcript": text, "voice": voice,
                "language": language,
                "output_format": {"container": "mp3", "sample_rate": 44100, "bit_rate": 128000}}
        resp = _cartesia_request("/tts/bytes", body)
        with resp:
            head = resp.read(1)
            ttfb = int((time.time() - t0) * 1000)
            blob = head + resp.read()
        LAST_TTS_META.clear()
        LAST_TTS_META.update(engine="cartesia", voice=voice, ttfb_ms=ttfb,
                             total_ms=int((time.time() - t0) * 1000), bytes=len(blob))
        if len(blob) < 2000:
            return False, "رد صوتي صغير أوي (%d بايت)" % len(blob)
        with open(path, "wb") as fh:
            fh.write(blob)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:300])


def _voice_groq(text: str, path: str, voice: str) -> tuple[bool, str]:
    """Groq Orpheus (عربي سعودي) — للمقارنة بس."""
    import urllib.error as _ue
    key = _provider_key("groq")
    if not key:
        return False, "مفتاح Groq مش محفوظ"
    body = {"model": "canopylabs/orpheus-arabic-saudi", "input": text,
            "voice": voice or "lulwa", "response_format": "wav"}
    req = urllib.request.Request("https://api.groq.com/openai/v1/audio/speech",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            head = resp.read(1)
            ttfb = int((time.time() - t0) * 1000)
            blob = head + resp.read()
    except _ue.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        return False, "HTTP %s: %s" % (exc.code, detail)
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:200])
    LAST_TTS_META.clear()
    LAST_TTS_META.update(engine="groq", voice=voice, ttfb_ms=ttfb,
                         total_ms=int((time.time() - t0) * 1000), bytes=len(blob))
    if len(blob) < 2000:
        return False, "رد صوتي صغير أوي"
    with open(path, "wb") as fh:
        fh.write(blob)
    return True, ""


def _fish_call(path: str, body=None, raw: bool = False):
    import urllib.error as _ue
    key = _provider_key("fish")
    if not key:
        raise RuntimeError("مفتاح Fish مش محفوظ")
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    if body is not None:
        headers["model"] = "s3-pro-free"
    req = urllib.request.Request("https://api.fish.audio" + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            blob = resp.read()
    except _ue.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError("HTTP %s: %s" % (exc.code, detail)) from exc
    if raw:
        return blob
    return json.loads(blob.decode())


def fish_voices(language: str = "ar", query: str = "") -> dict:
    path = "/model?language=" + urllib.parse.quote(language) + "&page_size=30&page_number=1"
    if query:
        path += "&title=" + urllib.parse.quote(query)
    return _fish_call(path)


def _voice_fish(text: str, path: str, voice: str, model: str = "s3-pro-free"):
    """Fish Audio TTS — موديل s3-pro-free. بيقيس أول بايت (TTFB) والزمن الكلي."""
    import urllib.error as _ue
    key = _provider_key("fish")
    if not key:
        return False, "مفتاح Fish مش محفوظ"
    body = {"text": text, "format": "mp3", "language": "ar", "normalize": True}
    if voice:
        body["reference_id"] = voice
    req = urllib.request.Request(
        "https://api.fish.audio/v1/tts",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                 "model": model})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            head = resp.read(1)
            ttfb = int((time.time() - t0) * 1000)
            blob = head + resp.read()
    except _ue.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        return False, "HTTP %s: %s" % (exc.code, detail)
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:300])
    LAST_TTS_META.clear()
    LAST_TTS_META.update(engine="fish", voice=voice, ttfb_ms=ttfb,
                         total_ms=int((time.time() - t0) * 1000), bytes=len(blob))
    if len(blob) < 2000:
        return False, "رد صوتي صغير أوي (%d بايت)" % len(blob)
    with open(path, "wb") as fh:
        fh.write(blob)
    return True, ""


def _voice_line(text: str, path: str, voice: str) -> bool:
    """الصوت: Gemini TTS الأول، وبعده edge-tts بمحاولات، وآخر حل gTTS."""
    import asyncio as _asyncio
    import random as _random
    if _voice_gemini(text, path):
        return True
    ai_mod = _holder.get("ai")
    loop = _holder.get("loop")
    if ai_mod is not None and loop is not None and hasattr(ai_mod, "edge_say"):
        # صوت واحد بس: ممنوع التبديل لصوت تاني — إعادة محاولة بنفس الصوت، وبعدها فشل.
        for attempt in range(3):
            try:
                audio = _asyncio.run_coroutine_threadsafe(
                    ai_mod.edge_say(text, voice), loop).result(timeout=120)
                if audio and len(audio) > 1500:
                    with open(path, "wb") as fh:
                        fh.write(audio)
                    return True
            except Exception as exc:  # noqa: BLE001
                log(f"voice attempt {attempt + 1} failed ({voice}): {type(exc).__name__}")
            time.sleep(1.5 + attempt + _random.random() * 2)
    return False


def _scene_audio(scenes, work):
    """صوت واحد: كل جملة مظبوطة على مدة مشهدها، وبعدها loudnorm."""
    import cine
    parts = []
    for s in scenes:
        wav = os.path.join(work, "a%d.wav" % s["i"])
        cine.fit_audio(os.path.join(work, "v%d.mp3" % s["i"]), s["dur"], wav)
        parts.append(wav)
    alist = os.path.join(work, "alist.txt")
    with open(alist, "w") as fh:
        for item in parts:
            fh.write("file '%s'\n" % item)
    out = os.path.join(work, "voice.m4a")
    run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "concat", "-safe", "0",
                     "-i", alist, "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000",
                     "-ac", "2", out])
    if run.returncode != 0:
        raise RuntimeError("تجهيز الصوت فشل: " + run.stderr[-300:])
    return out


RENDER_QUEUE_KEY = "renderqueue"
RENDER_QUEUE_FILE = WORKSPACE / "render_queue.json"
_RENDER_LOCK = threading.Lock()
_RENDER_TABLE = {"ok": False}


def _render_db():
    """اتصال مباشر بـTurso — الطابور لازم يعيش بعد أي ريستارت أو ديبلوي."""
    try:
        import db_local
        conn = db_local.connect()
    except Exception as exc:  # noqa: BLE001
        log(f"render queue db connect failed: {type(exc).__name__}: {exc}")
        return None
    if not _RENDER_TABLE["ok"]:
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS render_queue ("
                         "id TEXT PRIMARY KEY, payload TEXT, status TEXT, "
                         "claimed_at INTEGER, created INTEGER)")
            conn.commit()
            _RENDER_TABLE["ok"] = True
        except Exception as exc:  # noqa: BLE001
            log(f"render queue table failed: {type(exc).__name__}: {exc}")
            return None
    return conn


def _render_queue() -> list:
    """للاستخدام الداخلي/التشخيص بس — القراءة بتاعة الـrunner بتمر على _render_claim."""
    conn = _render_db()
    if conn is not None:
        try:
            rows = conn.execute("SELECT payload FROM render_queue ORDER BY created").fetchall()
            return [json.loads(r[0]) for r in rows]
        except Exception as exc:  # noqa: BLE001
            log(f"render queue read failed: {type(exc).__name__}: {exc}")
    try:
        if RENDER_QUEUE_FILE.exists():
            items = json.loads(RENDER_QUEUE_FILE.read_text(encoding="utf-8"))
            if isinstance(items, list):
                return items
    except Exception as exc:  # noqa: BLE001
        log(f"render queue file read failed: {type(exc).__name__}: {exc}")
    return []


def _render_enqueue(item: dict) -> None:
    item = dict(item)
    item.setdefault("status", "pending")
    item.setdefault("created", int(time.time()))
    conn = _render_db()
    if conn is not None:
        try:
            with _RENDER_LOCK:
                conn.execute("INSERT OR REPLACE INTO render_queue (id, payload, status, claimed_at, created)"
                             " VALUES (?, ?, ?, ?, ?)",
                             (item["id"], json.dumps(item, ensure_ascii=False), item["status"],
                              0, int(item["created"])))
                conn.commit()
            return
        except Exception as exc:  # noqa: BLE001
            log(f"render queue insert failed: {type(exc).__name__}: {exc}")
    with _RENDER_LOCK:
        try:
            items = []
            if RENDER_QUEUE_FILE.exists():
                items = json.loads(RENDER_QUEUE_FILE.read_text(encoding="utf-8")) or []
            items = [it for it in items if it.get("id") != item["id"]] + [item]
            tmp = RENDER_QUEUE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(items[-50:], ensure_ascii=False), encoding="utf-8")
            tmp.replace(RENDER_QUEUE_FILE)
        except Exception as exc:  # noqa: BLE001
            log(f"render queue file save failed: {type(exc).__name__}: {exc}")


def _render_claim() -> dict | None:
    """بيدي أقدم جوب مستني ويعلّمه claimed (وبيرجع اللي اتساب أكتر من ٢٠ دقيقة)."""
    now = int(time.time())
    conn = _render_db()
    if conn is not None:
        try:
            with _RENDER_LOCK:
                # أي جوب عدّى عليه ١٥ دقيقة بيتعلّم failed — جوب ميّت مينفعش يعطّل الطابور للأبد.
                conn.execute("UPDATE render_queue SET status = 'failed', claimed_at = ? "
                             "WHERE status IN ('pending', 'claimed') AND created < ?",
                             (now, now - 900))
                conn.commit()
                rows = conn.execute(
                    "SELECT id, payload FROM render_queue WHERE status = 'pending'"
                    " OR (status = 'claimed' AND claimed_at < ?) ORDER BY created LIMIT 1",
                    (now - 1200,)).fetchall()
                if not rows:
                    return None
                rid, payload = rows[0]
                conn.execute("UPDATE render_queue SET status = 'claimed', claimed_at = ? WHERE id = ?",
                             (now, rid))
                conn.commit()
            item = json.loads(payload)
            item.update(status="claimed", claimed_at=now)
            return item
        except Exception as exc:  # noqa: BLE001
            log(f"render queue claim failed: {type(exc).__name__}: {exc}")
    with _RENDER_LOCK:
        try:
            if not RENDER_QUEUE_FILE.exists():
                return None
            items = json.loads(RENDER_QUEUE_FILE.read_text(encoding="utf-8")) or []
            pick = None
            for it in items:
                state = it.get("status")
                if state == "pending" or (state == "claimed" and now - int(it.get("claimed_at") or 0) > 1200):
                    pick = it
                    break
            if not pick:
                return None
            pick["status"] = "claimed"
            pick["claimed_at"] = now
            RENDER_QUEUE_FILE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            return pick
        except Exception as exc:  # noqa: BLE001
            log(f"render queue file claim failed: {type(exc).__name__}: {exc}")
    return None


def _render_finish(job_id: str, status: str) -> dict:
    """بيعلّم الجوب خلص ويرجّع بياناته (chat_id والكابشن) حتى لو الـinstance اتريستارت."""
    conn = _render_db()
    item: dict = {}
    if conn is not None:
        try:
            with _RENDER_LOCK:
                rows = conn.execute("SELECT payload FROM render_queue WHERE id = ?", (job_id,)).fetchall()
                if rows:
                    item = json.loads(rows[0][0])
                conn.execute("UPDATE render_queue SET status = ? WHERE id = ?", (status, job_id))
                conn.commit()
            return item
        except Exception as exc:  # noqa: BLE001
            log(f"render queue finish failed: {type(exc).__name__}: {exc}")
    with _RENDER_LOCK:
        try:
            if RENDER_QUEUE_FILE.exists():
                items = json.loads(RENDER_QUEUE_FILE.read_text(encoding="utf-8")) or []
                for it in items:
                    if it.get("id") == job_id:
                        it["status"] = status
                        it["finished"] = int(time.time())
                        item = it
                RENDER_QUEUE_FILE.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            log(f"render queue file finish failed: {type(exc).__name__}: {exc}")
    return item


def _dispatch_render_workflow(job_id: str) -> bool:
    """يوقّظ render.yml فورًا (workflow_dispatch) بدل ما يستنى cron كل ٥ دقايق."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    repo = os.environ.get("GITHUB_REPO", "").strip()
    if not token or not repo:
        log("dispatch skipped: GITHUB_TOKEN/GITHUB_REPO مش متظبطين")
        return False
    branch = os.environ.get("GITHUB_BRANCH", "main").strip() or "main"
    url = "https://api.github.com/repos/%s/actions/workflows/render.yml/dispatches" % repo
    body = json.dumps({"ref": branch, "inputs": {"job_id": job_id}}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "ai-bot-render-dispatch",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ok = resp.status in (204, 201, 200)
        log("dispatch sent for " + job_id)
        return ok
    except Exception as exc:  # noqa: BLE001
        log(f"dispatch failed: {type(exc).__name__}: {exc}")
        return False


def _remote_enqueue(job_id: str, topic: str, chat_id: int | None, kind: str | None) -> None:
    """مفيش أي شغل تقيل في عملية الويب: بنسجّل الطلب في الطابور ونرجّع على طول.
    السكربت والصوت والصور بتتعمل على GitHub Actions (ذاكرة 7 جيجا) —
    السيرفر هنا 512 ميجا بس، وأي توليد صوت جوّه العملية بيقتلها بـOOM."""
    job = VIDEO_JOBS[job_id]
    job.update(status="remote", steps="queued")
    spec = _content_spec(kind)
    opts = job.get("opts") or {}
    _render_enqueue({"id": job_id, "topic": topic, "chat_id": chat_id,
                     "kind": kind or "",
                     "voice": spec.get("voice", "ar-EG-ShakirNeural"),
                     "rate": spec.get("rate", "-12%"),
                     "target": opts.get("target") or None,
                     "fast": bool(opts.get("fast")),
                     "status": "pending", "created": int(time.time())})
    _dispatch_render_workflow(job_id)
    _log_job("video", topic, "running", "queued")

def _video_worker(job_id: str, topic: str, do_send: bool = False,
                  chat_id: int | None = None, kind: str | None = None,
                  daily: str | None = None) -> None:
    import time as _time
    job = VIDEO_JOBS[job_id]
    log(f"video worker start {job_id} topic={topic[:40]!r} chat={chat_id}")
    # جوبات قديمة راجعة من الاستعادة بتعمل حلقة أعطال (OOM) — بنسيبها تمشي
    try:
        _age = time.time() - float(job.get("started") or time.time())
    except Exception:  # noqa: BLE001
        _age = 0.0
    if _age > 900:
        job.update(status="error", error="stale job")
        log(f"video job {job_id} stale ({int(_age)}s) — skipped")
        _log_job("video", topic, "failed", "stale")
        return
    # المسار الأول: لقطات حقيقية من BigModel CogVideoX في نفس العملية (لو المفتاح موجود).
    # لو فشل، بنرجع للرندر الخارجي بهدوء — من غير أي رسالة خطأ للمستخدم.
    try:
        import videobig  # noqa: PLC0415
        _big_ready = videobig.available()
        log(f"videobig import ok available={_big_ready}")
    except Exception as exc:  # noqa: BLE001
        _big_ready = False
        log(f"videobig import failed: {type(exc).__name__}: {str(exc)[:200]}")
    # مسار BigModel لسه مش مستقر (بيوقّع العملية) — متقفل افتراضيًا لحد ما يتشخّص
    if (os.environ.get("VIDEO_BIG") or "1").strip() == "0":
        job.update(status="error", error="video path paused")
        _log_job("video", topic, "failed", "video paused")
        _b = _holder.get("bot")
        if chat_id and _b:
            try:
                _bot_call(_b.send_message, chat_id,
                          "الفيديو مش جاهز عندي دلوقتي — بشتغل عليه وهقولك أول ما يظبط.")
            except Exception as exc:  # noqa: BLE001
                log(f"pause notice failed: {type(exc).__name__}")
        return
    if _big_ready:
        job.update(status="running", queue_pos=0)
        try:
            _seconds = int((opts or {}).get("target") or (opts or {}).get("duration") or 10)
        except Exception:  # noqa: BLE001
            _seconds = 10
        _seconds = max(5, min(60, _seconds))
        plan = {"ok": False, "error": "skipped"}
        # الوقت المتوقع قبل ما يبدأ: عدد اللقطات ÷ ٢ في المرة × ٧٠ ث + التركيب
        try:
            _shots = max(1, min(8, int(round(_seconds / 5.0))))
            _eta = ((_shots + 1) // 2) * 70 + 50
            _b0 = _holder.get("bot")
            if chat_id and _b0:
                _bot_call(_b0.send_message, chat_id,
                          "هجهّز فيديو %d ثانية (%d لقطة) — هيوصلك في حوالي %d دقيقة."
                          % (_seconds, _shots, max(1, int(round(_eta / 60.0)))))
        except Exception as exc:  # noqa: BLE001
            log(f"eta line failed: {type(exc).__name__}")
        # الترجمة بقت جوّه plan_urls بنداء HTTP مباشر لـGroq (مفيش loop، مفيش وقوع)
        try:
            plan = videobig.plan_urls(topic, _seconds, "", None, True, "")
        except Exception as exc:  # noqa: BLE001
            plan = {"ok": False, "error": "%s: %s" % (type(exc).__name__, str(exc)[:140])}
        if plan.get("ok"):
            # السيرفر 512 ميجا: مفيش تنزيل ولا ffmpeg هنا — اللقطات بتتركّب على Actions
            log("video big clips ready: %d" % len(plan.get("clips") or []))
            spec = _content_spec(kind)
            _render_enqueue({"id": job_id, "topic": topic, "chat_id": chat_id,
                             "kind": kind or "",
                             "voice": spec.get("voice", "ar-EG-ShakirNeural"),
                             "rate": spec.get("rate", "-12%"),
                             "target": plan.get("seconds") or _seconds,
                             "fast": False,
                             "caption": plan.get("title") or topic,
                             "clips": plan.get("clips") or [],
                             "clip_captions": plan.get("captions") or [],
                             "clip_title": plan.get("title") or "",
                             "clip_seconds": plan.get("seconds") or _seconds})
            job.update(status="remote", steps="clips-ready")
            _log_job("video", topic, "running", "big clips")
            if jobs_db is not None:
                try:
                    jobs_db.start(job_id)
                except Exception:  # noqa: BLE001
                    pass
            try:
                _dispatch_render_workflow(job_id)
            except Exception as exc:  # noqa: BLE001
                log(f"workflow dispatch failed: {type(exc).__name__}: {str(exc)[:120]}")
            return
        log("videobig plan failed (%s)" % str(plan.get("error"))[:120])
        # ممنوع فيديو فاضي: لو اللقطات مش جاهزة بنقول للمستخدم مرة واحدة
        job.update(status="error", error="clips failed: %s" % str(plan.get("error"))[:100])
        _log_job("video", topic, "failed", "big clips failed")
        _b2 = _holder.get("bot")
        if chat_id and _b2:
            try:
                _bot_call(_b2.send_message, chat_id,
                          "الفيديو مش جاهز عندي دلوقتي — بشتغل عليه وهقولك أول ما يظبط.")
            except Exception as exc:  # noqa: BLE001
                log(f"fail notice failed: {type(exc).__name__}")
        return
    # افتراضي: رندر خارجي على GitHub Actions. "local" للتجربة المحلية بس —
    # أي رندر جوّه عملية الويب بيقتل الخدمة على الخطة المجانية.
    _render_mode = (os.environ.get("VIDEO_RENDER_ENABLED") or "").strip().lower()
    if _render_mode != "local":
        job.update(status="remote", steps="script")
        if jobs_db is not None:
            try:
                jobs_db.start(job_id)
            except Exception:  # noqa: BLE001
                pass

        def _remote_watchdog(jid=job_id, topic_=topic, job_=job):
            """مراقبة صامتة: لو مفيش نتيجة، بنعيد إرسال الجوب بهدوء — من غير أي رسالة للمستخدم."""
            for _attempt in range(6):
                _time.sleep(VIDEO_JOB_LIMIT / 6.0)
                if job_.get("status") == "done":
                    return
                if job_.get("status") == "error":
                    return
                try:
                    _dispatch_render_workflow(jid)
                except Exception as exc:  # noqa: BLE001
                    log(f"quiet redispatch failed: {type(exc).__name__}: {exc}")
            if job_.get("status") in ("remote", "running", "queued"):
                job_.update(status="error", error="timeout")
                _log_job("video", topic_, "failed", "quiet retry exhausted")
                if jobs_db is not None:
                    try:
                        jobs_db.finish(jid, "error", "timeout")
                    except Exception:  # noqa: BLE001
                        pass

        threading.Thread(target=_remote_watchdog, daemon=True).start()
        try:
            _remote_enqueue(job_id, topic, chat_id, kind)
        except Exception as exc:  # noqa: BLE001
            _fail(f"remote: {type(exc).__name__}: {exc}", str(exc))
            return
        return
    job.update(status="running", queue_pos=0)
    started = job["started"]
    def _tell(text: str) -> None:
        target = job.get("chat_id")
        bot = _holder.get("bot")
        if not target or not bot:
            return
        try:
            _bot_call(bot.send_message, target, text)
        except Exception as exc:  # noqa: BLE001
            log(f"job notify failed: {type(exc).__name__}: {exc}")

    job["_tell"] = _tell

    def _status_loop(job_=job):
        """تحديث كل ٣٠ ثانية — المستخدم لازم يعرف هو مستني إيه."""
        while job_.get("status") in ("running", "queued", "remote"):
            _time.sleep(30)
            if job_.get("status") not in ("running", "queued", "remote"):
                return
            el = int(_time.time() - float(job_.get("started") or _time.time()))
            left = max(1, int((VIDEO_JOB_LIMIT - el) / 60) + 1)
            try:
                _tell(f"🎬 فيديو — شغال، فاضل حوالي {left} دقيقة.")
            except Exception:  # noqa: BLE001
                return

    threading.Thread(target=_status_loop, daemon=True).start()
    _log_job("video", topic, "running")
    if jobs_db is not None:
        try:
            jobs_db.start(job_id)
        except Exception as exc:  # noqa: BLE001
            log(f"jobs start failed: {type(exc).__name__}: {exc}")

    def _fail(message: str, detail: str = "", user_text: str = "") -> None:
        """مسار واحد للفشل: الذاكرة + سجل الجوبات + الداتابيز + إبلاغ المستخدم."""
        job.update(status="error", error=message)
        # النقطة بترجع للمستخدم لو الفيديو فشل بعد الخصم
        try:
            uid = job.get("uid")
            if uid and not job.get("_refunded"):
                import points_core as _pc  # noqa: PLC0415
                if _pc.refund(uid, "video", "video-failed"):
                    job["_refunded"] = True
                    log("video refund ok uid=%s" % uid)
        except Exception as exc:  # noqa: BLE001
            log("video refund failed: %s" % type(exc).__name__)
        _log_job("video", topic, "failed", detail or message)
        if jobs_db is not None:
            try:
                jobs_db.finish(job_id, "error", message)
            except Exception as exc:  # noqa: BLE001
                log(f"jobs fail record failed: {type(exc).__name__}: {exc}")
        _tell(user_text or ("مقدرتش أكمّل الفيديو المرة دي — " + message[:120]
                            + ". قولي تحب أجرب تاني بإعدادات مختلفة؟"))

    def _watchdog(job=job, topic=topic):
        _time.sleep(VIDEO_JOB_LIMIT)
        if job.get("status") in ("queued", "running"):
            job.update(status="error", error="timeout: الجوب عدّى السقف الزمني")
            job["_cancelled"] = True  # يوقف الشغل فعلًا بين المشاهد
            _log_job("video", topic, "failed", "watchdog timeout")
            if jobs_db is not None:
                try:
                    jobs_db.finish(job_id, "error", "watchdog timeout")
                except Exception:  # noqa: BLE001
                    pass
            tell = job.get("_tell")
            if callable(tell):
                tell("الفيديو واخد وقت أطول من المسموح، فوقفت المحاولة دي. "
                     "أقدر أجربه تاني بمشاهد أقل أو مدة أقصر — قولي تحب أنهي.")

    threading.Thread(target=_watchdog, daemon=True).start()

    try:
        import cine
    except Exception as exc:  # noqa: BLE001
        _fail(f"cine: {type(exc).__name__}: {exc}", str(exc))
        return

    spec = _content_spec(kind)
    job["kind"] = kind or ""
    script = _gemini_script(topic, spec.get("hint", ""))
    job["script"] = script
    meta = _gemini_meta(topic, script, spec.get("hint", ""))
    job["meta"] = meta

    work = os.path.join(str(WORKSPACE), f"vid-{job_id}")
    try:
        os.makedirs(work, exist_ok=True)
        catalog = cine.load_catalog()
    except Exception as exc:  # noqa: BLE001
        _fail(f"كتالوج اللقطات: {exc}", str(exc))
        return

    lines = cine.split_script(script)
    if len(lines) < 3:
        _fail("السكربت قصير أوي (أقل من ٣ جمل)", "short script")
        return

    job["steps"] = "voice"
    job["peak_mb"] = cine.peak_mb()
    import voice_single  # noqa: PLC0415
    voice_all = os.path.join(work, "voice_all.mp3")
    durations = []
    if _voice_line("\n".join(lines), voice_all, spec.get("voice", "ar-EG-ShakirNeural")):
        try:
            durations = voice_single.split_by_silence(voice_all, lines, work)
            log("voice: نداء واحد -> %d مقطع في %.1f ث" % (len(durations), _time.time() - job["started"]))
        except Exception as exc:  # noqa: BLE001
            log(f"single-call split failed: {type(exc).__name__}: {exc}")
            durations = []
    if len(durations) != len(lines):  # رجوع آمن للطريقة القديمة لو النداء الواحد فشل
        durations = []
        for i, line in enumerate(lines):
            mp3 = os.path.join(work, f"v{i}.mp3")
            if not _voice_line(line, mp3, spec.get("voice", "ar-EG-ShakirNeural")):
                _fail(f"الصوت فشل على السطر {i + 1}", f"tts line {i + 1}")
                return
            durations.append(cine.media_dur(mp3))

    job["peak_after_voice_mb"] = cine.peak_mb()
    mp4 = os.path.join(work, "final.mp4")
    ok, problems, metrics, scenes = False, [], [], []
    for attempt in (1, 2):
        if _time.time() - started > VIDEO_JOB_LIMIT - 40:
            problems = problems or ["الوقت خلص قبل ما الرندر يخلص"]
            break
        job["steps"] = f"render {attempt}"
        try:
            video, scenes = cine.build(script, topic, catalog, work, voice_lines=durations,
                                       avoid=job.get("gate_clips") or [], log=log,
                                       cancel=lambda: bool(job.get("_cancelled")))
            audio = _scene_audio(scenes, work)
            cine.mux(video, audio, mp4)
        except Exception as exc:  # noqa: BLE001
            _fail(f"رندر: {exc}", str(exc)[:200])
            return
        job["peak_after_render_mb"] = cine.peak_mb()
        ok, problems, metrics = cine.verify(mp4, scenes, work, log=log)
        job["peak_after_gate_mb"] = cine.peak_mb()
        job["gate"] = {"ok": ok, "problems": problems, "scenes": metrics}
        if ok:
            break
        job["gate_clips"] = [s["clip"] for s in scenes]
        log("بوابة الجودة راسبة (محاولة %d): %s" % (attempt, "; ".join(problems[:3])))

    if not ok:
        _fail("الفيديو مرجّعش معايير الجودة: " + "; ".join(problems[:3]),
              "gate: " + "; ".join(problems[:3]))
        return

    job["mb"] = round(os.path.getsize(mp4) / 1048576, 2)
    job["file"] = mp4
    job["scenes"] = [{"clip": s["clip"], "dur": s["dur"], "motion": s["motion"],
                      "text": s["text"]} for s in scenes]
    job["render_seconds"] = round(_time.time() - started, 1)
    job["image_model"] = "pexels"

    caption = f"{meta['caption']}\n\n{meta['hashtags']}"
    if daily:
        caption += "\n\nلو موافق على النشر اكتب: انشر"
    caption = caption[:1000]

    sent = False
    bot = _holder.get("bot")
    admin = os.environ.get("ADMIN_ID", "").strip()
    target = chat_id
    if not target and do_send and admin.isdigit():
        target = int(admin)
    if target and bot:
        try:
            with open(mp4, "rb") as fh:
                _bot_call(bot.send_video, target, fh, caption=caption, supports_streaming=True)
            sent = True
            job["sent_to"] = target
            if daily:
                _kv_json_put(f"approve:{target}", {
                    "job_id": job_id, "email": daily, "kind": kind or "",
                    "file": mp4, "caption": meta["caption"],
                    "description": meta["description"], "hashtags": meta["hashtags"],
                    "at": int(time.time())})
        except Exception as exc:  # noqa: BLE001
            log(f"send video failed: {type(exc).__name__}: {exc}")
            job["send_error"] = str(exc)[:200]

    job["status"] = "done"
    job["sent"] = sent
    if jobs_db is not None:
        try:
            jobs_db.finish(job_id, "done")
        except Exception as exc:  # noqa: BLE001
            log(f"jobs done record failed: {type(exc).__name__}: {exc}")
    _log_job("video", topic, "done" if sent else "ready",
             f"{job.get('mb')}MB في {job['render_seconds']}ث، بوابة: "
             + ("نجحت" if ok else "راسبة") + (" — اتبعت" if sent else " — جاهز"))


@app.get("/api/scheduler")
def api_scheduler():
    """مفتاح إيقاف الجدولة. الافتراضي مقفول؛ on=1 يفتح، on=0 يقفل."""
    key = request.args.get("key", "")
    on = request.args.get("on", "")
    if not SETUP_KEY or key != SETUP_KEY:
        return {"ok": False, "error": "unauthorized"}
    if on == "":
        return {"ok": True, "on": bool(_kv_json_get(SCHED_FLAG_KEY).get("on"))}
    want = on.strip().lower() in ("1", "true", "yes", "on")
    _kv_json_put(SCHED_FLAG_KEY, {"on": want, "at": int(time.time())})
    log(f"scheduler flag set to {want}")
    return {"ok": True, "on": want}


@app.get("/api/tts-bench")
def api_tts_bench():
    """يقيس زمن الصوت: edge-tts مقابل Gemini TTS. بيرجّع أرقام بس."""
    if not _key_ok():
        abort(403)
    import asyncio as _asyncio
    import base64 as _b64
    import urllib.request as _ur
    lines = ["في نص الليل الدنيا كلها", "الصبر مش ضعف", "واللي بيستنى بيفرح"]
    out = {"lines": len(lines), "edge": {}, "gemini": {}}

    ai_mod = _holder.get("ai")
    loop = _holder.get("loop")
    for voice in ("ar-EG-ShakirNeural", "ar-EG-SalmaNeural"):
        t0 = time.time()
        ok, fails = 0, 0
        if ai_mod is not None and loop is not None:
            for line in lines:
                try:
                    audio = _asyncio.run_coroutine_threadsafe(
                        ai_mod.edge_say(line, voice), loop).result(timeout=60)
                    if audio and len(audio) > 1000:
                        ok += 1
                    else:
                        fails += 1
                except Exception:  # noqa: BLE001
                    fails += 1
        out["edge"][voice] = {"seconds": round(time.time() - t0, 1), "ok": ok, "failed": fails}

    for model in ("gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"):
        t0 = time.time()
        ok, fails, bytes_total = 0, 0, 0
        for line in lines:
            try:
                payload = {"contents": [{"parts": [{"text": line}]}],
                           "generationConfig": {"responseModalities": ["AUDIO"],
                                                "speechConfig": {"voiceConfig": {
                                                    "prebuiltVoiceConfig": {"voiceName": "Kore"}}}}}
                req = _ur.Request(
                    "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
                    % (model, GOOGLE_KEY),
                    data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"})
                with _ur.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode())
                parts = data["candidates"][0]["content"]["parts"]
                audio = b""
                for part in parts:
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        audio = _b64.b64decode(inline["data"])
                        break
                if len(audio) > 1000:
                    ok += 1
                    bytes_total += len(audio)
                else:
                    fails += 1
            except Exception as exc:  # noqa: BLE001
                fails += 1
                out["gemini"].setdefault(model + ":error", str(exc)[:120])
        out["gemini"][model] = {"seconds": round(time.time() - t0, 1), "ok": ok,
                                "failed": fails, "bytes": bytes_total}
    return jsonify(out)


@app.get("/api/models")
def api_models():
    if not _key_ok():
        abort(403)
    if not GOOGLE_KEY:
        return jsonify(ok=False, error="GOOGLE_API_KEY مش موجود")
    try:
        with urllib.request.urlopen(
                f"https://generativelanguage.googleapis.com/v1beta/models?key={GOOGLE_KEY}",
                timeout=40) as resp:
            data = json.loads(resp.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 502
    names = [m.get("name", "").split("/")[-1] for m in data.get("models", [])]
    return jsonify(ok=True, count=len(names), models=names,
                   image=[n for n in names if "image" in n],
                   tts=[n for n in names if "tts" in n or "speech" in n])




# ---- طابور الرندر: مشهد واحد في المرة عشان المجانيين ميعطّلوش بعض ----
import queue as _queue  # noqa: E402

VIDEO_QUEUE: "_queue.Queue" = _queue.Queue()
_QUEUE_LOCK = threading.Lock()
_DISPATCHER: dict = {"threads": []}


def _dispatch_loop() -> None:
    while True:
        job_id, topic, do_send, chat_id, kind, daily = VIDEO_QUEUE.get()
        try:
            _video_worker(job_id, topic, do_send, chat_id, kind, daily)
        except Exception as exc:  # noqa: BLE001
            log(f"video worker crashed: {type(exc).__name__}: {exc}")
            job = VIDEO_JOBS.get(job_id) or {}
            job.update(status="error", error=f"{type(exc).__name__}: {exc}")
            if jobs_db is not None:
                try:
                    jobs_db.finish(job_id, "error", f"{type(exc).__name__}: {exc}")
                except Exception:  # noqa: BLE001
                    pass
        finally:
            VIDEO_QUEUE.task_done()


VIDEO_WORKERS = 1  # أقصى عدد رندرات في نفس الوقت (باقي الطلبات تستنى في الطابور)


def _ensure_dispatcher() -> None:
    with _QUEUE_LOCK:
        alive = [t for t in _DISPATCHER.get("threads", []) if t.is_alive()]
        while len(alive) < VIDEO_WORKERS:
            thread = threading.Thread(target=_dispatch_loop, daemon=True)
            alive.append(thread)
            thread.start()
        _DISPATCHER["threads"] = alive
    if not _DISPATCHER.get("restored"):
        _DISPATCHER["restored"] = True
        try:
            _queue_restore()
        except Exception as exc:  # noqa: BLE001
            log(f"queue restore skipped: {type(exc).__name__}: {exc}")
        try:
            _jobs_restore()
        except Exception as exc:  # noqa: BLE001
            log(f"jobs restore skipped: {type(exc).__name__}: {exc}")
        try:
            threading.Thread(target=_warm_catalog, name="cine-warm", daemon=True).start()
        except Exception as exc:  # noqa: BLE001
            log(f"warm thread failed: {type(exc).__name__}: {exc}")


# ---- جدولة الفيديو اليومي: الحالة في Turso مش في الذاكرة ----
SCHED_KEY = "sched:last"
SCHED_FLAG_KEY = "flag:scheduler"      # مفتاح الإيقاف: {"on": true} بس هو اللي بيخلي الجدولة تشتغل
SCHED_INTERVAL = 240  # ثواني بين كل فحص
_SCHED = {"thread": None}


def _kv_json_get(key: str) -> dict:
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if not ai or not loop:
        return {}
    try:
        raw = asyncio.run_coroutine_threadsafe(ai.KeyValue.fetch(key), loop).result(timeout=10)
    except Exception:  # noqa: BLE001
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _kv_json_put(key: str, payload: dict) -> None:
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if not ai or not loop:
        return
    try:
        asyncio.run_coroutine_threadsafe(
            ai.KeyValue.put(key, json.dumps(payload, ensure_ascii=False)), loop).result(timeout=10)
    except Exception as exc:  # noqa: BLE001
        log(f"kv put {key} failed: {type(exc).__name__}: {exc}")


def _cairo_now():
    return datetime.now(timezone(timedelta(hours=2)))


def _tg_chat_for(email: str) -> int | None:
    """تليجرام آيدي المستخدم لو مربوط، وإلا الأدمن (المالك) كحل مؤقت."""
    mapping = _kv_json_get(f"tg:{email}")
    try:
        if mapping.get("id"):
            return int(mapping["id"])
    except Exception:  # noqa: BLE001
        pass
    admin = os.environ.get("ADMIN_ID", "").strip()
    return int(admin) if admin.isdigit() else None


def _scheduler_tick() -> int:
    """يبعت job لكل قناة نشطة فات ميعادها النهاردة — مرة واحدة في اليوم."""
    import site_plans  # noqa: PLC0415
    if not _kv_json_get(SCHED_FLAG_KEY).get("on"):
        return 0          # الافتراضي مقفول: مفيش أي نشر تلقائي
    now = _cairo_now()
    today = now.strftime("%Y-%m-%d")
    state = _kv_json_get(SCHED_KEY)
    due = []
    for email, channel in site_plans.active_channels():
        cid = str(channel.get("id") or "")
        if not cid:
            continue
        if state.get(cid) == today:
            continue
        try:
            slot = int(channel.get("slot_hour", -1))
        except (TypeError, ValueError):
            slot = -1
        if slot < 0 or now.hour < slot:
            continue
        due.append((email, channel))
    for email, channel in due:
        chat_id = _tg_chat_for(email)
        kind = channel.get("content_type") or "islamic"
        topic = (channel.get("name") or "فيديو اليوم").strip()[:80]
        job_id = start_video_job(topic, chat_id, kind, daily=email)
        state[str(channel.get("id"))] = today
        log(f"daily job {job_id} queued for {email} ({kind})")
    if due:
        _kv_json_put(SCHED_KEY, state)
    return len(due)


def _scheduler_loop() -> None:
    _holder["ready"].wait(timeout=180)
    while True:
        try:
            _scheduler_tick()
        except Exception as exc:  # noqa: BLE001
            log(f"scheduler tick failed: {type(exc).__name__}: {exc}")
        time.sleep(SCHED_INTERVAL)


def _start_scheduler() -> None:
    thread = _SCHED.get("thread")
    if thread is not None and thread.is_alive():
        return
    thread = threading.Thread(target=_scheduler_loop, name="daily-scheduler", daemon=True)
    _SCHED["thread"] = thread
    thread.start()
    log("daily scheduler started")


try:
    import jobs_db  # noqa: E402  (جدول الـjobs في Turso)
except Exception as _exc:  # noqa: BLE001
    jobs_db = None
    log(f"jobs_db missing: {type(_exc).__name__}: {_exc}")

QUEUE_KEY = "videoqueue"


def _queue_persist() -> None:
    """يحفظ الـjobs اللي لسه ما خلصتش في Turso عشان ترجع بعد أي ريستارت."""
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if not ai or not loop:
        return
    items = []
    for jid, job in list(VIDEO_JOBS.items()):
        if job.get("status") in ("queued", "running"):
            items.append({"id": jid, "topic": job.get("topic", ""),
                          "kind": job.get("kind", ""), "chat": job.get("chat_id"),
                          "daily": job.get("daily", ""), "created": job.get("started")})
    try:
        asyncio.run_coroutine_threadsafe(
            ai.KeyValue.put(QUEUE_KEY, json.dumps(items, ensure_ascii=False)), loop
        ).result(timeout=10)
    except Exception as exc:  # noqa: BLE001
        log(f"queue persist failed: {type(exc).__name__}: {exc}")


def _queue_restore() -> None:
    """بيرجّع الـjobs المحفوظة للطابور بعد الإقلاع."""
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if not ai or not loop:
        return
    try:
        raw = asyncio.run_coroutine_threadsafe(ai.KeyValue.fetch(QUEUE_KEY), loop).result(timeout=10)
    except Exception as exc:  # noqa: BLE001
        log(f"queue restore failed: {type(exc).__name__}: {exc}")
        return
    if not raw:
        return
    try:
        items = json.loads(raw)
    except Exception:  # noqa: BLE001
        return
    for item in items:
        jid = item.get("id") or secrets.token_hex(6)
        if jid in VIDEO_JOBS:
            continue
        VIDEO_JOBS[jid] = {"status": "queued", "topic": item.get("topic", ""),
                           "started": item.get("created") or time.time(),
                           "chat_id": item.get("chat"), "kind": item.get("kind", ""),
                           "daily": item.get("daily", ""), "restored": True}
        VIDEO_QUEUE.put((jid, item.get("topic", ""), False, item.get("chat"),
                         item.get("kind") or None, item.get("daily") or None))
    log(f"queue restored: {len(items)} job(s)")


def _restart_notice(chat_id, text: str) -> None:
    """رسالة للمستخدم بعد ريستارت لما الجوب بيتوه."""
    bot = _holder.get("bot")
    if not chat_id or not bot:
        return
    try:
        _bot_call(bot.send_message, chat_id, text)
    except Exception as exc:  # noqa: BLE001
        log(f"restart notice failed: {type(exc).__name__}: {exc}")


def _image_retry(row: dict) -> None:
    """بعد ريستارت: بيعيد توليد صورة كانت شغالة، ولو فشلت بيبلّغ صاحبها."""
    def _run() -> None:
        jid = row.get("id") or ""
        params = row.get("params") or {}
        prompt = (params.get("prompt") or "").strip()
        tg = str(row.get("tg_id") or "")
        chat_id = int(tg) if tg.isdigit() else None
        if not jid:
            return
        if not prompt or not chat_id:
            if jobs_db is not None:
                jobs_db.finish(jid, "error", "restart: مفيش بيانات كافية")
            return
        if jobs_db is not None:
            jobs_db.start(jid)
        path = os.path.join(str(WORKSPACE), "img-" + jid + ".jpg")
        done = False
        try:
            done = _pollinations_image(prompt, path)
        except Exception as exc:  # noqa: BLE001
            log(f"image retry failed: {type(exc).__name__}: {exc}")
        bot = _holder.get("bot")
        if done and bot:
            try:
                with open(path, "rb") as fh:
                    _bot_call(bot.send_photo, chat_id, fh, caption=prompt[:200])
                if jobs_db is not None:
                    jobs_db.finish(jid, "done")
                return
            except Exception as exc:  # noqa: BLE001
                log(f"image retry send failed: {type(exc).__name__}: {exc}")
        if jobs_db is not None:
            jobs_db.finish(jid, "error", "restart: التوليد فشل بعد الريستارت")
        _restart_notice(chat_id, "الصورة اللي كنت بجهزها وقفت مع إعادة تشغيل السيرفر، "
                                 "وجربت تاني وما نجحتش. ابعتلي تاني وأنا أعيدها.")

    threading.Thread(target=_run, daemon=True).start()


def _jobs_restore() -> None:
    """بيرجّع الـjobs اللي كانت pending/running وقت الريستارت من Turso."""
    if jobs_db is None:
        return
    rows = jobs_db.unfinished()
    if not rows:
        return
    requeued, retried, gave_up = 0, 0, 0
    for row in rows:
        jid = row.get("id") or ""
        if not jid:
            continue
        kind = (row.get("kind") or "video").strip()
        params = row.get("params") or {}
        tg = str(row.get("tg_id") or "")
        chat_id = int(tg) if tg.isdigit() else None
        attempts = int(row.get("attempts") or 0)
        if kind == "image":
            if attempts >= 2:
                jobs_db.finish(jid, "error", "restart: عدّى المحاولتين")
                _restart_notice(chat_id, "الصورة اللي كنت بجهزها وقفت مع إعادة تشغيل السيرفر "
                                         "وجربت مرتين. ابعتلي تاني وأنا أعيدها.")
                gave_up += 1
                continue
            _image_retry(row)
            retried += 1
            continue
        # الفيديو: إعادة للطابور
        if jid in VIDEO_JOBS:
            continue
        if attempts >= 2:
            jobs_db.finish(jid, "error", "restart: عدّى المحاولتين")
            _restart_notice(chat_id, "الفيديو اللي كنت بجهزه وقف مع إعادة تشغيل السيرفر "
                                     "وجربته مرتين. تحب أبدأه من جديد؟")
            gave_up += 1
            continue
        topic = params.get("topic") or ""
        VIDEO_JOBS[jid] = {"status": "queued", "topic": topic, "started": time.time(),
                           "chat_id": chat_id, "kind": params.get("kind") or "",
                           "daily": params.get("daily") or "", "restored": True}
        VIDEO_QUEUE.put((jid, topic, False, chat_id, params.get("kind") or None,
                         params.get("daily") or None))
        requeued += 1
    log(f"jobs restore: video requeued {requeued}, image retried {retried}, gave up {gave_up}")


_WARM = {"done": False}


def _warm_catalog(limit: int = 8) -> None:
    """بعد الإقلاع: يجهّز أشهر اللقطات مرة واحدة عشان أول جوب ما يدفعش التمن كله."""
    if _WARM["done"]:
        return
    _WARM["done"] = True
    try:
        import cine as _cine
        # prep_catalog بيقرا sys.argv وقت الاستيراد — بنحميه من أرجومنتات gunicorn
        _argv = sys.argv
        sys.argv = [(_argv[0] if _argv else "app")]
        try:
            import prep_catalog as _prep
            _prep.main()  # التسخين بقى نداء صريح بدل ما يحصل وقت الاستيراد
        finally:
            sys.argv = _argv
    except Exception as exc:  # noqa: BLE001
        log(f"warm skipped: {type(exc).__name__}: {exc}")
        return
    try:
        os.makedirs(_cine.PREP_DIR, exist_ok=True)
        _prep.OUT_DIR = _cine.PREP_DIR
        catalog = _cine.load_catalog()
        tags = list(_cine.TAG_FALLBACK)
        picked = _cine.pick_clips(catalog, tags, max(4, limit))
        done = 0
        for cand in picked:
            dst = os.path.join(_cine.PREP_DIR, "%s.mp4" % cand["id"])
            if os.path.exists(dst):
                continue
            src = os.path.join(tempfile.gettempdir(), "warm_%s.mp4" % cand["id"])
            try:
                if not os.path.exists(src):
                    _cine.download_clip(cand["url"], src)
                _prep.bake(src, dst)
                done += 1
                log(f"warm: {cand['id']} جاهز ({done})")
            except Exception as exc:  # noqa: BLE001
                log(f"warm failed {cand['id']}: {type(exc).__name__}: {str(exc)[:120]}")
        log(f"warm done: {done} clips")
    except Exception as exc:  # noqa: BLE001
        log(f"warm error: {type(exc).__name__}: {exc}")


def queue_position(job_id: str) -> int:
    """كام job قبله في الطابور (٠ يعني بيترندر دلوقتي)."""
    pending = list(VIDEO_QUEUE.queue)
    for idx, item in enumerate(pending):
        if item[0] == job_id:
            return idx + 1
    return 0


VIDEO_ETA_TEXT = "تمام، بجهّز الفيديو."


# الفيديو متوقف في عملية الويب: طلب واحد كان بيوقّع الخدمة ٤ دقايق (OOM على ٥١٢ ميجا).
# القرار: مفيش أي توليد فيديو هنا خالص. الرد سطر واحد، والبناء الحقيقي بره العملية.
VIDEO_PAUSED = True
VIDEO_PAUSED_LINE = "الفيديو مش جاهز عندي دلوقتي — بشتغل عليه وهقولك أول ما يظبط."


def start_video_job(topic: str, chat_id: int | None = None, kind: str | None = None,
                    daily: str | None = None, opts: dict | None = None) -> str:
    """يحط job الفيديو في الطابور ويرجّع الآيدي (بيتنادى من البوت على تليجرام)."""
    if VIDEO_PAUSED:
        _pid = secrets.token_hex(6)
        VIDEO_JOBS[_pid] = {"status": "paused", "topic": topic, "started": time.time(),
                            "chat_id": chat_id, "message": VIDEO_PAUSED_LINE}
        log(f"video paused: job {_pid} refused (no work started)")
        _b = _holder.get("bot")
        if chat_id and _b:
            try:
                _bot_call(_b.send_message, chat_id, VIDEO_PAUSED_LINE)
            except Exception as exc:  # noqa: BLE001
                log(f"video paused notice failed: {type(exc).__name__}: {exc}")
        return _pid
    if free_chain is not None:
        try:
            _q = free_chain.quota_status()
        except Exception as exc:  # noqa: BLE001
            log(f"quota check failed: {type(exc).__name__}: {exc}")
            _q = None
        if _q and _q.get("left") is not None and _q["left"] <= 0:
            _qid = secrets.token_hex(6)
            VIDEO_JOBS[_qid] = {"status": "quota_done", "topic": topic,
                                "started": time.time(), "chat_id": chat_id,
                                "message": _q.get("message") or ""}
            _b = _holder.get("bot")
            if chat_id and _b:
                try:
                    _bot_call(_b.send_message, chat_id, _q.get("message") or "")
                except Exception as exc:  # noqa: BLE001
                    log(f"quota notice failed: {type(exc).__name__}: {exc}")
            return _qid
    job_id = secrets.token_hex(6)
    log(f"video job {job_id} created topic={topic[:40]!r} chat={chat_id} opts={opts}")
    VIDEO_JOBS[job_id] = {"status": "queued", "topic": topic, "started": time.time(),
                          "chat_id": chat_id, "kind": kind or "", "daily": daily or "",
                          "opts": opts or {}}
    _ensure_dispatcher()
    VIDEO_QUEUE.put((job_id, topic, False, chat_id, kind, daily))
    VIDEO_JOBS[job_id]["queue_pos"] = queue_position(job_id)
    _queue_persist()
    if jobs_db is not None:
        try:
            jobs_db.open_job(job_id, kind or "video", tg_id=chat_id,
                             params={"topic": topic, "kind": kind or "", "daily": daily or ""})
        except Exception as exc:  # noqa: BLE001
            log(f"jobs open failed: {type(exc).__name__}: {exc}")
    bot = _holder.get("bot")
    if chat_id and bot:
        try:
            _bot_call(bot.send_message, chat_id,
                      VIDEO_ETA_TEXT)
        except Exception as exc:  # noqa: BLE001
            log(f"start notice failed: {type(exc).__name__}: {exc}")

    def _ensure_dispatched() -> None:
        """لو الـworker ماسكش الجوب في ٤ ثواني، بنبعته بنفسنا — الطلب ما يعلّقش في الطابور."""
        for _ in range(12):
            time.sleep(0.5)
            job = VIDEO_JOBS.get(job_id) or {}
            if str(job.get("status") or "") not in ("queued", ""):
                return
        log("dispatch watchdog: enqueueing %s directly" % job_id)
        try:
            _remote_enqueue(job_id, topic, chat_id, kind)
        except Exception as exc:  # noqa: BLE001
            log(f"watchdog enqueue failed: {type(exc).__name__}: {exc}")

    try:
        threading.Thread(target=_ensure_dispatched, daemon=True).start()
    except Exception:  # noqa: BLE001
        pass
    return job_id


@app.route("/api/vision", methods=["POST"])
def api_vision():
    """مطابقة لقطة/صورة مع جملة — بوابة الرؤية للـrunner."""
    if not _key_ok():
        abort(403)
    payload = request.get_json(force=True, silent=True) or {}
    sentence = str(payload.get("sentence") or "").strip()
    image_url = str(payload.get("image_url") or "").strip()
    image_b64 = str(payload.get("image_b64") or "").strip()
    if not sentence:
        return jsonify(ok=False, error="sentence مطلوب"), 400
    if not image_url and not image_b64:
        return jsonify(ok=False, error="image_url أو image_b64 مطلوب"), 400
    if image_b64 and not image_b64.startswith("data:"):
        image_b64 = "data:image/jpeg;base64," + image_b64
    if not GOOGLE_KEY:
        return jsonify(ok=False, error="GOOGLE_API_KEY مش موجود على الخدمة"), 502
    prompt = (
        "أنت مراجع بصري صارم لفيديو كرتوني/سينمائي. عندك جملة واحدة وصورة واحدة.\n"
        "قرارك: هل الصورة تعبّر عن الجملة فعلًا (نفس الموضوع والفاعل والمشهد)؟\n"
        "ارفض لو الموضوع مختلف، أو المشهد مش بيوصف الجملة، أو فيه نص/علامة مائية، "
        "أو الصورة ثابتة مش فيها أي عنصر حركة/حدث واضح.\n"
        'رد بـJSON فقط: {"match": true|false, "confidence": 0.0-1.0, "reason": "سطر واحد"}\n'
        "الجملة: " + sentence
    )
    body = {
        "model": GEMINI_MODEL_NAME,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": image_url or image_b64}},
        ]}],
        "temperature": 0,
    }
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + GOOGLE_KEY})
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode())
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    except Exception as exc:
        log("vision failed: %s: %s" % (type(exc).__name__, exc))
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 502
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return jsonify(ok=False, error="رد الموديل مش JSON", raw=text[:300]), 502
    try:
        verdict = json.loads(m.group(0))
    except ValueError:
        return jsonify(ok=False, error="JSON غير صالح", raw=text[:300]), 502
    return jsonify(ok=True,
                   match=bool(verdict.get("match")),
                   confidence=float(verdict.get("confidence") or 0),
                   reason=str(verdict.get("reason") or "")[:300])


@app.route("/api/tts/key", methods=["GET", "POST"])
def api_tts_key_save():
    """يحفظ مفتاح مزوّد صوت في الداتابيز (مشفّر). SETUP_KEY فقط.

    بيقبل GET كمان (name/value في الكويري) عشان المتصفح يقدر يبعت مفتاح
    من صفحة المزوّد عن طريق تنقّل عادي — المفتاح ما يعدّيش على أي طرفية.
    """
    if not _key_ok():
        abort(403)
    payload = request.get_json(force=True, silent=True) or {}
    name = str(payload.get("name") or request.args.get("name") or "minimax").strip().lower()
    value = str(payload.get("value") or request.args.get("value") or "").strip()
    if name not in ("minimax", "fish", "hume", "cartesia", "groq", "camb"):
        return jsonify(ok=False, error="مزوّد غير معروف"), 400
    if len(value) < 8:
        return jsonify(ok=False, error="مفتاح قصير"), 400
    try:
        import admin_panel  # noqa: PLC0415
        admin_panel.secret_put("tts:" + name, value)
        admin_panel.log_action("tts-key", name)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
    return jsonify(ok=True, name=name, saved=True, has=bool(_minimax_key()))


@app.get("/api/debug/recent")
def api_debug_recent():
    """آخر رسائل المستخدمين + آخر الأصوات — للتشخيص بس."""
    if not _key_ok():
        abort(403)
    limit = int(request.args.get("limit") or 6)
    ai = _holder.get("ai")
    out = {"voice_events": [], "voice_log": [], "last_stt": {}, "messages": []}
    if ai is not None:
        out["voice_events"] = list(getattr(ai, "VOICE_EVENTS", []) or [])
        out["voice_log"] = list(getattr(ai, "VOICE_LOG", []) or [])[-5:]
        out["last_stt"] = dict(getattr(ai, "LAST_STT", {}) or {})
        try:
            loop = _holder.get("loop")
            coro = ai.ChatMessage.filter(order_by="id desc", limit=limit)
            if loop is not None:
                rows = asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=20)
            else:
                rows = asyncio.run(coro)
            out["messages"] = [{"id": r._data.get("id"), "user_id": r._data.get("user_id"),
                                "role": r._data.get("role"),
                                "content": (r._data.get("content") or "")[:400],
                                "at": r._data.get("created_at")} for r in rows]
        except Exception as exc:  # noqa: BLE001
            out["messages_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
    return jsonify(out)


@app.post("/api/doc/extract")
def api_doc_extract():
    """استخراج من صورة/PDF (base64) — نفس مسار البوت، للاختبار."""
    if not _key_ok():
        abort(403)
    payload = request.get_json(force=True, silent=True) or {}
    b64 = str(payload.get("image_b64") or "")
    mime = str(payload.get("mime") or "image/jpeg")
    hint = str(payload.get("hint") or "")
    if not b64:
        return jsonify(ok=False, error="image_b64 مطلوب"), 400
    import base64 as _b64
    try:
        data = _b64.b64decode(b64)
    except Exception:  # noqa: BLE001
        return jsonify(ok=False, error="base64 غلط"), 400
    ai = _holder.get("ai")
    if ai is None:
        return jsonify(ok=False, error="البوت لسه مش جاهز"), 503
    doc = ai._gemini_vision(data, mime, hint)
    if doc.get("error"):
        return jsonify(ok=False, error=doc["error"]), 502
    return jsonify(ok=True, kind=doc.get("kind"), title=doc.get("title"),
                   text=doc.get("text"), draft=doc.get("draft"),
                   missing=doc.get("missing"), rendered=ai.doc_render(doc))


@app.get("/api/voice/simulate")
def api_voice_simulate():
    """يشغّل مسار الرد الصوتي الحقيقي (speak) ويقول الـengine/الصوت + الـhash."""
    if not _key_ok():
        abort(403)
    text = (request.args.get("text") or "").strip()
    gender = (request.args.get("gender") or "male").strip()
    if not text:
        return jsonify(ok=False, error="text فاضي"), 400
    ai = _holder.get("ai")
    if ai is None:
        return jsonify(ok=False, error="البوت لسه مش جاهز"), 503
    import hashlib as _hl
    import asyncio as _asyncio
    try:
        engine, voice, audio = _asyncio.run(ai.speak(text, gender))
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:200])), 500
    return jsonify(ok=True, gender=gender, engine=engine, voice=voice,
                   chars=len(text), bytes=len(audio or b""),
                   sha256=_hl.sha256(audio or b"").hexdigest())


@app.get("/api/voice/raw")
def api_voice_raw():
    """mp3 خام من Fish مباشرة (للمقارنة بالـhash بتاع مسار البوت)."""
    if not _key_ok():
        abort(403)
    text = (request.args.get("text") or "").strip()
    voice = (request.args.get("voice") or "").strip()
    if not text or not voice:
        return jsonify(ok=False, error="text/voice مطلوبين"), 400
    ai = _holder.get("ai")
    if ai is None:
        return jsonify(ok=False, error="البوت لسه مش جاهز"), 503
    import hashlib as _hl
    blob = ai.fish_say(text, voice)
    if not blob:
        return jsonify(ok=False, error="fish رجّع فاضي"), 502
    return jsonify(ok=True, voice=voice, bytes=len(blob),
                   sha256=_hl.sha256(blob).hexdigest())


@app.get("/api/tts/selfcheck")
def api_tts_selfcheck():
    """تشخيص: هل مفتاح Fish متاح للبوت؟ وإيه الـIDs المستخدمة؟ (من غير أي سرّ)."""
    if not _key_ok():
        abort(403)
    ai = _holder.get("ai")
    info = {"ok": True, "web_fish_key": bool(_provider_key("fish"))}
    try:
        import admin_panel  # noqa: PLC0415
        info["admin_panel"] = True
        info["web_secret"] = bool(admin_panel.secret_get("tts:fish"))
    except Exception as exc:  # noqa: BLE001
        info["admin_panel"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    if ai is not None:
        info["bot_module"] = True
        info["male_id"] = getattr(ai, "MALE_VOICE_DEFAULT", "")
        info["female_id"] = getattr(ai, "FEMALE_VOICE_DEFAULT", "")
        info["fish_timeout"] = getattr(ai, "FISH_TIMEOUT", 0)
        info["voice_events"] = list(getattr(ai, "VOICE_EVENTS", []) or [])
        try:
            info["bot_fish_key"] = bool(ai._fish_tts_key())
        except Exception as exc:  # noqa: BLE001
            info["bot_fish_key"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    else:
        info["bot_module"] = False
    return jsonify(info)


@app.get("/api/tts/voices")
def api_tts_voices():
    """قائمة أصوات MiniMax — من غير أي مفتاح في الرد."""
    if not _key_ok():
        abort(403)
    engine = (request.args.get("engine") or "minimax").strip().lower()
    lang = (request.args.get("lang") or "ar").strip()
    try:
        if engine == "cartesia":
            items = cartesia_voices(lang)
            out = []
            for item in items:
                out.append({"voice_id": item.get("id"),
                            "name": item.get("name"),
                            "gender": item.get("gender"),
                            "language": item.get("language"),
                            "description": (item.get("description") or "")[:120],
                            "is_public": item.get("is_public")})
            return jsonify(ok=True, engine="cartesia", count=len(out), voices=out[:200])
        if engine == "fish":
            data = fish_voices(lang, (request.args.get("q") or "").strip())
            items = data.get("items") or data.get("models") or []
            out = []
            for item in items:
                out.append({"voice_id": item.get("_id") or item.get("id"),
                            "name": item.get("title") or item.get("name"),
                            "lang": item.get("language"),
                            "likes": item.get("like_count")})
            return jsonify(ok=True, engine="fish", count=len(out), voices=out[:100])
        data = minimax_voices()
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, engine=engine, error="%s: %s" % (type(exc).__name__, str(exc)[:300])), 502
    out = []
    for item in (data.get("system_voice") or []) + (data.get("voice_cloning") or []):
        out.append({"voice_id": item.get("voice_id"), "name": item.get("voice_name"),
                    "lang": item.get("language") or item.get("description")})
    return jsonify(ok=True, engine="minimax", count=len(out), voices=out[:200])


VOICE_CONFIG_KEY = "voice:config"


def _apply_voice_config() -> dict:
    """يقرا إعدادات الصوت المحفوظة ويلزّقها على موديول البوت (من غير ديبلوي)."""
    ai = _holder.get("ai")
    cfg = {}
    try:
        cfg = _kv_json_get(VOICE_CONFIG_KEY) or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    if ai is not None and cfg:
        try:
            if cfg.get("engine"):
                ai.VOICE_ENGINE = str(cfg["engine"]).lower()
            if cfg.get("female"):
                ai.CARTESIA_FEMALE_DEFAULT = str(cfg["female"])
            if cfg.get("male"):
                ai.CARTESIA_MALE_DEFAULT = str(cfg["male"])
            if "remote" in cfg:
                ai.VOICE_REMOTE_URL = str(cfg.get("remote") or "")
        except Exception:  # noqa: BLE001
            pass
    return cfg


@app.route("/api/voice/config", methods=["GET", "POST"])
def api_voice_config():
    """قراءة/تغيير محرّك الصوت والصوت المختار من غير ديبلوي."""
    if not _key_ok():
        abort(403)
    cfg = _apply_voice_config()
    if request.method == "POST":
        payload = request.get_json(force=True, silent=True) or {}
        for field in ("engine", "female", "male"):
            val = str(payload.get(field) or "").strip()
            if val:
                cfg[field] = val
        _kv_json_put(VOICE_CONFIG_KEY, cfg)
        _apply_voice_config()
    ai = _holder.get("ai")
    out = dict(cfg)
    if ai is not None:
        out["live"] = {"engine": getattr(ai, "VOICE_ENGINE", ""),
                       "female": getattr(ai, "CARTESIA_FEMALE_DEFAULT", ""),
                       "male": getattr(ai, "CARTESIA_MALE_DEFAULT", "")}
    return jsonify(ok=True, **out)


@app.route("/api/voice/remote", methods=["GET", "POST"])
def api_voice_remote():
    """تسجيل عنوان سيرفر الصوت البعيد (Colab + tunnel) وفحصه."""
    if not _key_ok():
        abort(403)
    cfg = _kv_json_get(VOICE_CONFIG_KEY) or {}
    if request.method == "POST":
        payload = request.get_json(force=True, silent=True) or {}
        url = str(payload.get("url") or "").strip().rstrip("/")
        if not url.startswith("https://"):
            return jsonify(ok=False, error="العنوان لازم يبدأ بـ https://"), 400
        cfg["remote"] = url
        cfg["engine"] = "remote"
        _kv_json_put(VOICE_CONFIG_KEY, cfg)
        _apply_voice_config()
    url = str(cfg.get("remote") or "")
    probe = {"ok": False, "ms": None}
    if url:
        t0 = time.time()
        try:
            with urllib.request.urlopen(url + "/health", timeout=6) as resp:
                probe = {"ok": resp.status == 200, "ms": int((time.time() - t0) * 1000),
                         "body": resp.read().decode()[:200]}
        except Exception as exc:  # noqa: BLE001
            probe = {"ok": False, "ms": int((time.time() - t0) * 1000),
                     "error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    return jsonify(ok=True, remote=url, engine=cfg.get("engine", ""), probe=probe)


@app.route("/api/tts", methods=["GET", "POST"])
def api_tts():
    """نص -> wav في نداء واحد بصوت واحد.

    GET /api/tts?key=SETUP_KEY&text=...&voice=ar-EG-SalmaNeural
    200 = audio/wav خام، 400 = نص فاضي/طويل، 502 = فشل التوليد.
    """
    if not _key_ok():
        abort(403)
    payload = request.get_json(force=True, silent=True) or {}
    text = (request.args.get("text") or payload.get("text") or "").strip()
    if not text:
        return jsonify(ok=False, error="text فاضي"), 400
    if len(text) > 4000:
        return jsonify(ok=False, error="النص طويل أوي (أقصى 4000 حرف)"), 400
    voice = (request.args.get("voice") or payload.get("voice") or "ar-EG-SalmaNeural").strip()
    engine = (request.args.get("engine") or payload.get("engine") or "").strip().lower()
    fish_model = (request.args.get("model") or payload.get("model") or "s3-pro-free").strip()
    started = time.time()
    try:
        import tempfile
        work = tempfile.mkdtemp(prefix="tts-")
        mp3 = os.path.join(work, "all.mp3")
        if engine == "fish":
            okf, errf = _voice_fish(text, mp3, voice, fish_model)
            if not okf:
                return jsonify(ok=False, engine="fish", voice=voice, error=errf), 502
        elif engine == "minimax":
            okm, errm = _voice_minimax(text, mp3, voice)
            if not okm:
                return jsonify(ok=False, engine="minimax", voice=voice, error=errm), 502
        elif engine == "cartesia":
            okc, errc = _voice_cartesia(text, mp3, voice,
                                        (request.args.get("lang") or payload.get("lang") or "ar").strip())
            if not okc:
                return jsonify(ok=False, engine="cartesia", voice=voice, error=errc), 502
        elif engine == "groq":
            okq, errq = _voice_groq(text, mp3, voice)
            if not okq:
                return jsonify(ok=False, engine="groq", voice=voice, error=errq), 502
        elif engine == "gemini":
            okg, errg = _voice_gemini_named(text, mp3, voice)
            if not okg:
                return jsonify(ok=False, engine="gemini", voice=voice, error=errg), 502
        elif not _voice_line(text, mp3, voice):
            return jsonify(ok=False, error="tts failed"), 502
        wav = os.path.join(work, "all.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", mp3, wav], capture_output=True)
        if not os.path.exists(wav):
            return jsonify(ok=False, error="convert failed"), 502
        log("tts ok: %d chars in %ss voice=%s" % (len(text), round(time.time() - started, 1), voice))
        out = send_file(wav, mimetype="audio/wav", as_attachment=False)
        try:
            out.headers["X-TTS-Meta"] = json.dumps(LAST_TTS_META)
        except Exception:  # noqa: BLE001
            pass
        return out
    except Exception as exc:
        log("tts failed: %s: %s" % (type(exc).__name__, exc))
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 502


@app.get("/api/render/voice")
def api_render_voice():
    """بيدي الـrunner ملف الصوت الجاهز (نداء Gemini واحد) بدل ما يعمل TTS بنفسه."""
    if not _key_ok():
        abort(403)
    job_id = request.args.get("id", "")
    info = None
    try:
        import voice as _voice_mod  # noqa: PLC0415
        info = _voice_mod.REGISTRY.get(job_id)
    except Exception as exc:  # noqa: BLE001
        log(f"voice registry failed: {type(exc).__name__}: {exc}")
        info = None
    path = (info or {}).get("wav_path") or ""
    if not path or not os.path.exists(path):
        # لو الخدمة اتعملها restart والذاكرة ضاعت، بنلاقي الملف على القرص.
        fallback = str(WORKSPACE / ("voice-" + job_id) / "voice.wav")
        path = fallback if os.path.exists(fallback) else ""
    if not path:
        log(f"voice file missing for job {job_id}")
        abort(404)
    return send_file(path, mimetype="audio/wav", as_attachment=False)


@app.get("/api/video/job")
def api_video_job():
    """يبدأ job فيديو حقيقي في الخلفية ويرجّع الآيدي."""
    if not _key_ok():
        abort(403)
    if free_chain is not None:
        try:
            _q = free_chain.quota_status()
        except Exception:  # noqa: BLE001
            _q = None
        if _q and _q.get("left") is not None and _q["left"] <= 0:
            return jsonify(ok=False, error="quota_done",
                           message=_q.get("message") or "",
                           used=_q.get("used"), limit=_q.get("limit")), 429
    topic = (request.args.get("topic") or "فكرة سريعة من ذكية").strip()[:300]
    do_send = request.args.get("send") == "1"
    job_id = secrets.token_hex(6)
    VIDEO_JOBS[job_id] = {"status": "queued", "topic": topic, "started": time.time()}
    _ensure_dispatcher()
    VIDEO_QUEUE.put((job_id, topic, do_send, None, None, None))
    VIDEO_JOBS[job_id]["queue_pos"] = queue_position(job_id)
    if jobs_db is not None:
        try:
            jobs_db.open_job(job_id, "video", tg_id=None, params={"topic": topic})
        except Exception as exc:  # noqa: BLE001
            log(f"jobs open failed: {type(exc).__name__}: {exc}")
    return jsonify(ok=True, job=job_id, topic=topic, send=do_send,
                   queue_pos=VIDEO_JOBS[job_id]["queue_pos"])


@app.get("/api/video/queue/clear")
def api_video_queue_clear():
    """يفرّغ الطابور والـjobs المعلقة (لازم مفتاح الإعداد)."""
    if not _key_ok():
        abort(403)
    dropped = []
    while True:
        try:
            item = VIDEO_QUEUE.get_nowait()
        except Exception:  # noqa: BLE001
            break
        dropped.append(item[0])
        VIDEO_JOBS.pop(item[0], None)
    for jid in list(VIDEO_JOBS.keys()):
        VIDEO_JOBS.pop(jid, None)
    try:
        _queue_persist()
    except Exception:  # noqa: BLE001
        pass
    log(f"queue cleared: {len(dropped)} dropped")
    return jsonify(ok=True, dropped=dropped)


@app.get("/api/jobs")
def api_jobs():
    """آخر الـjobs من الداتابيز (للتشخيص)."""
    if not _key_ok():
        abort(403)
    if jobs_db is None:
        return jsonify(ok=False, error="jobs_db مش متحمّل"), 500
    rows = jobs_db.recent(int(request.args.get("limit", 20) or 20))
    return jsonify(ok=True, count=len(rows), rows=rows, diag=jobs_db.diag())


@app.get("/api/video/status")
def api_video_status():
    if not _key_ok():
        abort(403)
    job_id = request.args.get("id", "")
    job = VIDEO_JOBS.get(job_id)
    if not job:
        return jsonify(ok=False, error="مفيش job بالآيدي ده", jobs=list(VIDEO_JOBS.keys())), 404
    # _tell دالة مش JSON — لازم تتشال قبل الرد
    safe = {k: v for k, v in job.items()
            if not str(k).startswith("_") and isinstance(v, (str, int, float, bool, list, dict, type(None)))}
    return jsonify(ok=True, job=safe)


@app.get("/api/render/pending")
def api_render_pending():
    """بيدي الـrunner أقدم جوب مستني (محمي بمفتاح الإعداد)."""
    if not _key_ok():
        abort(403)
    pick = _render_claim()
    if not pick:
        return jsonify(ok=True, job=None)
    job = VIDEO_JOBS.get(pick["id"]) or {}
    job.update(status="running", steps="remote-render")
    return jsonify(ok=True, job=pick)


@app.post("/api/render/result")
def api_render_result():
    """الـrunner بيرجّع الفيديو هنا، والبوت هو اللي بيبعته في رسالة واحدة بالكابشن."""
    if not _key_ok():
        abort(403)
    job_id = (request.form.get("id") or "").strip()
    status = (request.form.get("status") or "").strip()
    error = (request.form.get("error") or "").strip()
    caption = (request.form.get("caption") or "").strip()
    try:
        report = json.loads(request.form.get("report") or "{}")
    except Exception:  # noqa: BLE001
        report = {}
    record = _render_finish(job_id, "done" if status == "done" else "failed")
    job = VIDEO_JOBS.setdefault(job_id, {"topic": record.get("topic", ""), "started": time.time()})
    if status != "done":
        job.update(status="error", error=error or "الرندر فشل")
        _log_job("video", job.get("topic", ""), "failed", error[:200])
        return jsonify(ok=True, sent=False)
    upload = request.files.get("video")
    if not upload:
        job.update(status="error", error="مفيش ملف في النتيجة")
        return jsonify(ok=False, error="مفيش ملف"), 400
    work = os.path.join(str(WORKSPACE), f"vid-{job_id}")
    os.makedirs(work, exist_ok=True)
    mp4 = os.path.join(work, "final.mp4")
    upload.save(mp4)
    job.update(file=mp4, mb=round(os.path.getsize(mp4) / 1048576, 2), gate=report,
               render_seconds=report.get("seconds"), status="done", steps="done")
    try:  # نفس مسار الناتج للصفحة والبوت: /v/<job_id>.mp4
        import shutil  # noqa: PLC0415
        import videomake  # noqa: PLC0415
        os.makedirs(videomake.VID_DIR, exist_ok=True)
        shutil.copyfile(mp4, os.path.join(videomake.VID_DIR, job_id + ".mp4"))
        job["url"] = "/v/" + job_id + ".mp4"
    except Exception as exc:  # noqa: BLE001
        log(f"public copy failed: {type(exc).__name__}: {exc}")
    sent = False
    target = job.get("chat_id") or record.get("chat_id") or None
    caption = caption or record.get("caption") or job.get("caption") or ""
    bot = _holder.get("bot")
    if target and bot:
        try:
            with open(mp4, "rb") as fh:
                _bot_call(bot.send_video, target, fh,
                          caption=(caption or job.get("caption") or "")[:1000],
                          supports_streaming=True)
            sent = True
            job["sent"] = True
        except Exception as exc:  # noqa: BLE001
            job["send_error"] = str(exc)[:200]
            log(f"send video failed: {type(exc).__name__}: {exc}")
    _log_job("video", job.get("topic", ""), "done" if sent else "ready",
             f"{job.get('mb')}MB في {report.get('seconds')}ث، بوابة: نجحت"
             + (" — اتبعت" if sent else ""))
    return jsonify(ok=True, sent=sent, mb=job.get("mb"))


@app.get("/api/video/file")
def api_video_file():
    if not _key_ok():
        abort(403)
    job = VIDEO_JOBS.get(request.args.get("id", ""))
    path = (job or {}).get("file")
    if not path or not os.path.exists(path):
        return jsonify(ok=False, error="الملف مش جاهز"), 404
    return send_file(path, mimetype="video/mp4", as_attachment=True,
                     download_name="zakai-video.mp4")


@app.get("/api/render-test")
def api_render_test():
    """يبدأ اختبار حقيقي في الخلفية (عشان الطلب ميتعلقش)."""
    if not _key_ok():
        abort(403)
    job_id = secrets.token_hex(6)
    RENDER_JOBS[job_id] = {"status": "running", "started": time.time()}
    threading.Thread(target=_render_worker, args=(job_id, "جرب كده فيديو من ذكية على السيرفر"),
                     daemon=True).start()
    return jsonify(ok=True, job=job_id)


@app.get("/api/render-test/status")
def api_render_test_status():
    if not _key_ok():
        abort(403)
    job = RENDER_JOBS.get(request.args.get("id", ""))
    if not job:
        return jsonify(ok=False, error="مفيش job بالآيدي ده"), 404
    return jsonify(ok=True, job=job)


@app.get("/connect/youtube")
def connect_youtube():
    _u = (request.args.get("u") or "").strip()
    _t = (request.args.get("t") or "").strip()
    _tok_ok = bool(_u and _t and SETUP_KEY and hmac.compare_digest(_t, _yt_token(_u)))
    if not _tok_ok and not _key_ok():
        abort(403)
    if not (GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET):
        return ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;padding:24px'>"
                "<h3>إعداد يوتيوب لسه مش مكتمل على الخادم</h3>"
                "<p>لازم GOOGLE_OAUTH_CLIENT_ID و GOOGLE_OAUTH_CLIENT_SECRET الأول.</p></body></html>", 400)
    params = {
        "client_id": GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": (PUBLIC_URL or request.host_url.rstrip("/")) + "/connect/youtube/callback",
        "response_type": "code",
        "scope": YOUTUBE_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params))


@app.get("/connect/youtube/callback")
def connect_youtube_callback():
    error = request.args.get("error")
    if error:
        return f"<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;padding:24px'>تم الإلغاء: {error}</body></html>", 400
    code = request.args.get("code", "").strip()
    if not code:
        return "<html dir=rtl><meta charset=utf-8><body>مفيش كود موافقة.</body></html>", 400
    payload = urllib.parse.urlencode({
        "code": code,
        "client_id": GOOGLE_OAUTH_CLIENT_ID,
        "client_secret": GOOGLE_OAUTH_CLIENT_SECRET,
        "redirect_uri": (PUBLIC_URL or request.host_url.rstrip("/")) + "/connect/youtube/callback",
        "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=payload,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001
        log(f"youtube token exchange failed: {type(exc).__name__}: {exc}")
        return "<html dir=rtl><meta charset=utf-8><body>فشل تبادل الكود مع جوجل.</body></html>", 502
    refresh = body.get("refresh_token", "")
    if not refresh:
        return ("<html dir=rtl><meta charset=utf-8><body>جوجل مارجّعتش refresh token. "
                "جرّب تاني من اللينك ووافق من جديد.</body></html>", 400)
    saved = _persist_env("YOUTUBE_REFRESH_TOKEN", refresh)
    os.environ["YOUTUBE_REFRESH_TOKEN"] = refresh
    note = "اتحفظ في إعدادات الخدمة." if saved else "اتحفظ مؤقتًا لحد ما نحطه في إعدادات الخدمة."
    return ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;padding:24px'>"
            "<h3>تم ربط يوتيوب ✅</h3><p>" + note + " اقفل الصفحة وارجع للبوت.</p></body></html>", 200)


@app.get("/stats")
def stats():
    """حالة عامة فقط. أي تفاصيل أو نص مستخدم محتاجة SETUP_KEY — عزل بين المستخدمين."""
    out = dict(STATE)
    _now = int(time.time())
    _last = STATE.get("last_update_at") or 0
    _hb = STATE.get("hb") or 0
    out["updates_age"] = (_now - _last) if _last else None
    out["hb_age"] = (_now - _hb) if _hb else None
    out["stale"] = bool(STATE.get("ready")) and bool(_hb) and (_now - _hb) < 30 and (_now - _last) > 120
    ai = _holder.get("ai")
    try:
        ai.start_warmer()
    except Exception:  # noqa: BLE001
        pass
    key = (request.args.get("key") or "").strip()
    if not (SETUP_KEY and key and hmac.compare_digest(key, SETUP_KEY)):
        return jsonify({k: out.get(k) for k in ("bot_id", "bot_username", "ready", "pid",
                                                "updates", "processing", "last_update_at",
                                                "hb", "last_error", "updates_age", "hb_age",
                                                "stale") if k in out})
    timing = getattr(ai, "VOICE_TIMING", None) if ai is not None else None
    if isinstance(timing, dict):
        out["voice_timing"] = dict(timing)
        out["voice_cache"] = len(getattr(ai, "VOICE_CACHE", {}) or {})
        out["voice_events"] = list(getattr(ai, "VOICE_EVENTS", []) or [])
        out["fish_latency"] = list(getattr(ai, "FISH_LAT", []) or [])
        try:
            out["voice_engine"] = getattr(ai, "VOICE_ENGINE", "")
            out["cartesia_credits"] = ai.cartesia_budget()
        except Exception as exc:  # noqa: BLE001
            out["cartesia_credits"] = {"error": str(exc)[:120]}
        out["channel_intro"] = getattr(ai, "CHANNEL_INTRO_STATE", None)
        out["voice_engine_counts"] = dict(getattr(ai, "VOICE_ENGINE_COUNTS", {}) or {})
        try:
            out["voice_providers"] = ai.voice_providers()
        except Exception as exc:  # noqa: BLE001
            out["voice_providers"] = {"error": str(exc)[:120]}
    return jsonify(out)


@app.get("/api/providers")
@require_api_key
def api_providers():
    try:
        ai = ensure_ai()
    except Exception as exc:
        return jsonify(ok=False, providers=[], error=f"تعذر تحميل مزودي الذكاء: {type(exc).__name__}: {exc}"), 503
    names = ai.manager.names()
    arabic_labels = {
        "pollinations": "بولينيشنز",
        "phind": "فِند",
        "openrouter": "أوبن روتر",
        "deepinfra": "ديب إنفرا",
    }
    providers = []
    for name in names:
        provider = ai.manager.get(name)
        providers.append({
            "name": name,
            "label": arabic_labels.get(name, getattr(provider, "label", name)),
            "model": getattr(provider, "model", ""),
            "ready": bool(provider.ready()),
            "vision": bool(getattr(provider, "supports_vision", False)),
        })
    return jsonify(ok=True, providers=providers)


@app.post("/api/chat")
@require_api_key
def api_chat():
    try:
        ai = ensure_ai()
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر تحميل الذكاء الاصطناعي: {type(exc).__name__}: {exc}"), 503

    payload = request.get_json(force=True, silent=True) or {}
    prompt = str(payload.get("prompt") or "").strip()
    messages = payload.get("messages")
    provider = str(payload.get("provider") or "").strip() or None
    model = str(payload.get("model") or "").strip() or None

    if not isinstance(messages, list):
        messages = [{"role": "user", "content": prompt}] if prompt else []
    messages = [
        {"role": str(item.get("role") or "user"),
         "content": str(item.get("content") or "")}
        for item in messages
        if isinstance(item, dict) and str(item.get("content") or "").strip()
    ][-30:]
    if not messages:
        return jsonify(ok=False, error="اكتب طلبك أولًا"), 400

    # البوت بيقوم في thread منفصل؛ لو الطلب وصل قبل ما الـloop يشتغل (بعد restart مثلاً)
    # لازم نقومه هنا، وإلا run_coroutine_threadsafe هتضرب AttributeError على None.
    if not STATE["ready"] and not _holder["error"]:
        thread = _holder.get("thread")
        if thread is None or not thread.is_alive():
            threading.Thread(target=ensure_booted, daemon=True).start()
    loop = _holder["loop"]
    try:
        coro = ai.manager.chat(messages, provider=provider, model=model)
        if loop is not None and loop.is_running():
            result = asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=180)
        else:
            result = asyncio.run(coro)
        return jsonify(
            ok=True,
            text=result.text,
            provider=result.provider,
            model=result.model,
            elapsed=result.elapsed,
        )
    except Exception as exc:
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 502


@app.get("/api/live")
@require_api_key
def api_live():
    """فحص طبقة المعلومات الحيّة من السيرفر نفسه: بيرجّع المصادر والزمن."""
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify(ok=False, error="اكتب سؤال للبحث"), 400
    try:
        import live_info  # noqa: PLC0415
        result = live_info.fetch(q[:200])
        return jsonify(ok=True, needs_live=live_info.needs_live(q), **result)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 502


SELFTEST_IMAGE_PATH = "/tmp/zakai_selftest_image.bin"
SELFTEST_IMAGE_INFO: dict = {}


@app.get("/api/selftest/files/<kind>")
@require_api_key
def api_selftest_file_download(kind: str):
    """بيرجّع الملف اللي اتبني في /api/selftest/files عشان يفتح ويتشاف."""
    path = os.path.join("/tmp", "selftest_file_" + "".join(ch for ch in kind if ch.isalnum()))
    if not os.path.exists(path):
        return jsonify(ok=False, error="مفيش ملف — نادي /api/selftest/files الأول"), 404
    mimes = {"pdf": "application/pdf",
             "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
             "txt": "text/plain; charset=utf-8", "csv": "text/csv; charset=utf-8",
             "html": "text/html; charset=utf-8", "python": "text/x-python; charset=utf-8"}
    return send_file(path, mimetype=mimes.get(kind, "application/octet-stream"),
                     as_attachment=True, download_name="selftest." + kind)


@app.get("/api/selftest/files")
@require_api_key
def api_selftest_files():
    """بيبني كل أنواع الملفات على السيرفر ويرجّع الأحجام — دليل حقيقي مش كلام."""
    topic = (request.args.get("t") or "خطة تسويق لمحل ملابس نسائية في القاهرة").strip()
    out = []
    try:
        import files_make as _fm  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="import: %s: %s" % (type(exc).__name__, str(exc)[:160])), 200
    def _make_py(spec):
        title = (spec.get("title") or "app").strip()
        slug = "".join(ch for ch in title if ch.isalnum() or ch in "-_")[:24] or "app"
        code = ("#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"
                "# ملف مولّد لـ: %s\n\n"
                "def main() -> None:\n"
                "    print(\"أهلاً بيك\")\n\n\n"
                "if __name__ == \"__main__\":\n    main()\n" % title)
        return code.encode("utf-8"), slug + ".py"

    makers = [("pdf", getattr(_fm, "make_pdf", None)),
              ("docx", getattr(_fm, "make_docx", None)),
              ("xlsx", getattr(_fm, "make_xlsx", None)),
              ("pptx", getattr(_fm, "make_pptx", None)),
              ("txt", getattr(_fm, "make_txt", None)),
              ("csv", getattr(_fm, "make_csv", None)),
              ("html", getattr(_fm, "make_html_doc", None)),
              ("python", _make_py)]
    for kind, fn in makers:
        started = time.time()
        if fn is None:
            out.append({"kind": kind, "ok": False, "error": "missing function"})
            continue
        try:
            spec = _fm.build_plan(topic, topic[:40])
            body, name = fn(spec)
            if body:
                try:
                    with open(os.path.join("/tmp", "selftest_file_" + kind), "wb") as fh:
                        fh.write(body)
                except OSError:
                    pass
            out.append({"kind": kind, "ok": bool(body), "bytes": len(body or b""),
                        "name": name, "ms": int((time.time() - started) * 1000),
                        "head": (body or b"")[:120].decode("utf-8", "ignore")})
        except Exception as exc:  # noqa: BLE001
            out.append({"kind": kind, "ok": False,
                        "error": "%s: %s" % (type(exc).__name__, str(exc)[:160]),
                        "ms": int((time.time() - started) * 1000)})
    return jsonify(ok=all(item.get("ok") for item in out), files=out)


@app.get("/api/selftest/guard")
@require_api_key
def api_selftest_guard():
    """اختبار حاجز الـJSON: بيرجّع النص اللي هيتبعت فعلًا (فاضي = مفيش إرسال)."""
    text = request.args.get("t") or ""
    try:
        ai = ensure_ai()
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="ai load: %s" % type(exc).__name__), 503
    try:
        cleaned = ai._clean_out(text)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s" % type(exc).__name__), 500
    return jsonify(ok=True, sent=bool(cleaned), out=cleaned)


@app.get("/api/selftest/image")
@require_api_key
def api_selftest_image():
    """اختبار حقيقي لمسار الصور من غير تليجرام: بيرجّع المزوّد والزمن والخطأ."""
    prompt = (request.args.get("p") or "").strip()
    if not prompt:
        return jsonify(ok=False, error="p مطلوب"), 400
    try:
        ai = ensure_ai()
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="ai load: %s" % type(exc).__name__), 503
    loop = _holder.get("loop")
    if loop is None:
        return jsonify(ok=False, error="bot loop not ready"), 503
    env_state = {"cf_account": bool((os.environ.get("CF_ACCOUNT_ID") or "").strip()),
                 "cf_token": bool((os.environ.get("CF_API_TOKEN") or "").strip()),
                 "google": bool((os.environ.get("GOOGLE_API_KEY") or "").strip())}
    started = time.time()
    try:
        raw = asyncio.run_coroutine_threadsafe(
            ai.generate_image(prompt), loop).result(timeout=180)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, ms=int((time.time() - started) * 1000), provider="", path="",
                       error="%s: %s" % (type(exc).__name__, str(exc)[:200]),
                       attempts=list(getattr(ai, "IMAGE_LAST_ATTEMPTS", []) or []))
    ms = int((time.time() - started) * 1000)
    attempts = list(getattr(ai, "IMAGE_LAST_ATTEMPTS", []) or [])
    if not raw:
        first_err = ""
        for item in attempts:
            if item.get("error"):
                first_err = "%s: %s" % (item.get("provider"), item.get("error"))
                break
        return jsonify(ok=False, ms=ms, provider="", path="", error=first_err[:200],
                       attempts=attempts, env=env_state)
    try:
        with open(SELFTEST_IMAGE_PATH, "wb") as fh:
            fh.write(raw)
    except OSError as exc:
        return jsonify(ok=False, ms=ms, error="write failed: %s" % type(exc).__name__)
    provider = ""
    for item in attempts:
        if item.get("ok"):
            provider = item.get("provider", "")
    return jsonify(ok=True, ms=ms, provider=provider, path=SELFTEST_IMAGE_PATH,
                   bytes=len(raw), attempts=attempts, error="", env=env_state)


@app.get("/api/selftest/image/last")
@require_api_key
def api_selftest_image_last():
    if not os.path.exists(SELFTEST_IMAGE_PATH):
        return jsonify(ok=False, error="مفيش صورة من آخر اختبار"), 404
    return send_file(SELFTEST_IMAGE_PATH, mimetype="image/jpeg")


MODEL_TEST_PROMPTS = (
    ("logic", "لو ٣ قطط بيخلصوا ٣ علب تونة في ٣ دقايق، ١٠٠ قطة هيخلصوا كام علبة في ١٠٠ دقيقة؟"),
    ("math", "احسب ١٧٪ من ٢٤٨٠ جنيه وقول الناتج بالخطوات."),
    ("open", "اشرح في ٣ سطور ليه السما زرقا."),
    ("style", "اكتب رسالة اعتذار قصيرة بالعامية المصرية لعميل اتأخرت طلبيته يومين."),
    ("compare", "قارن بين فتح فرع جديد وزيادة الإنتاج، ٣ نقط لكل اختيار."),
)


def _model_probe(model: str, prompt: str) -> dict:
    """يقيس زمن أول توكن والزمن الكلي لموديل واحد على برومبت واحد (streaming)."""
    if not GOOGLE_KEY:
        return {"ok": False, "model": model, "error": "GOOGLE_API_KEY مش موجود"}
    url = ("https://generativelanguage.googleapis.com/v1beta/models/%s"
           ":streamGenerateContent?alt=sse&key=%s" % (model, GOOGLE_KEY))
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    t0 = time.time()
    ttft = None
    out = []
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if not chunk or chunk == "[DONE]":
                    continue
                if ttft is None:
                    ttft = int((time.time() - t0) * 1000)
                try:
                    data = json.loads(chunk)
                except Exception:  # noqa: BLE001
                    continue
                for cand in (data.get("candidates") or []):
                    for part in (((cand.get("content") or {}).get("parts")) or []):
                        piece = part.get("text") or ""
                        if piece:
                            out.append(piece)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "model": model, "ttft_ms": ttft,
                "total_ms": int((time.time() - t0) * 1000),
                "error": "%s: %s" % (type(exc).__name__, exc)[:200]}
    text = "".join(out).strip()
    return {"ok": bool(text), "model": model, "ttft_ms": ttft,
            "total_ms": int((time.time() - t0) * 1000), "chars": len(text),
            "text": text[:700]}


@app.get("/api/selftest/model")
@require_api_key
def api_selftest_model():
    """?m=model1,model2 — يجرب كل موديل على ٥ برومبتات مصرية ويرجّع الأزمنة والردود."""
    models = [m.strip() for m in (request.args.get("m") or "").split(",") if m.strip()]
    if not models:
        return jsonify(ok=False, error="حدد موديل أو أكتر في m"), 400
    only = (request.args.get("case") or "").strip()
    rows = []
    for model in models[:4]:
        cases = []
        for name, prompt in MODEL_TEST_PROMPTS:
            if only and name != only:
                continue
            res = _model_probe(model, prompt)
            res["case"] = name
            res["prompt"] = prompt
            cases.append(res)
        ok_count = sum(1 for c in cases if c.get("ok"))
        ttfts = [c["ttft_ms"] for c in cases if c.get("ttft_ms")]
        rows.append({"model": model, "ok": ok_count, "total": len(cases),
                     "ttft_avg_ms": int(sum(ttfts) / len(ttfts)) if ttfts else None,
                     "cases": cases})
    return jsonify(ok=True, results=rows)


SIM_CHAT_ID = int(os.environ.get("SIM_CHAT_ID", "999000111") or 0)
SIM: dict = {"events": [], "installed": False, "running": False}


def _now_ms() -> int:
    return int(time.time() * 1000)


SIM_FILE = os.path.join(tempfile.gettempdir(), "zakai_sim_events.jsonl")


def _sim_add(rec: dict) -> None:
    """يسجّل الحدث في الذاكرة وفي ملف مشترك — عشان كل الـworkers يشوفوا نفس التسجيل."""
    rec.setdefault("at", _now_ms())
    rec.setdefault("pid", os.getpid())
    SIM["events"].append(rec)
    if len(SIM["events"]) > 300:
        del SIM["events"][:150]
    try:
        with open(SIM_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _sim_clear() -> None:
    SIM["events"] = []
    try:
        open(SIM_FILE, "w", encoding="utf-8").close()
    except Exception:  # noqa: BLE001
        pass


def _sim_read(since: int = 0) -> list:
    out = []
    try:
        with open(SIM_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if int(rec.get("at") or 0) > since:
                    out.append(rec)
    except Exception:  # noqa: BLE001
        pass
    return out[-300:]


class _SimMsg:
    """رسالة وهمية بترجع من طبقة الإرسال وقت الاختبار — من غير أي اتصال بتليجرام."""

    def __init__(self, chat_id, message_id: int = 1):
        self.chat = type("SimChat", (), {"id": chat_id, "type": "private"})()
        self.message_id = message_id
        self.text = ""

    async def edit_text(self, text, **kw):
        _sim_add({"kind": "edit_text", "text": str(text)[:1500]})
        self.text = str(text)
        return self

    async def edit_reply_markup(self, **kw):
        return self

    async def delete(self):
        _sim_add({"kind": "delete"})
        return True


SIM_MEDIA_DIR = os.path.join(tempfile.gettempdir(), "zakai_sim_media")


def _input_size(obj) -> int:
    try:
        if obj is None:
            return 0
        if isinstance(obj, (bytes, bytearray)):
            return len(obj)
        if hasattr(obj, "read") and not isinstance(obj, str):
            try:
                pos = obj.tell() if hasattr(obj, "tell") else None
                blob = obj.read()
                if pos is not None and hasattr(obj, "seek"):
                    obj.seek(pos)
                return len(blob or b"")
            except Exception:  # noqa: BLE001
                return 0
        if isinstance(obj, str):
            return os.path.getsize(obj) if os.path.exists(obj) else 0
        for attr in ("file", "data", "input_file", "media"):
            val = getattr(obj, attr, None)
            if val is None:
                continue
            if isinstance(val, (bytes, bytearray)):
                return len(val)
            if isinstance(val, str) and os.path.exists(val):
                return os.path.getsize(val)
            if hasattr(val, "read"):
                try:
                    pos = val.tell() if hasattr(val, "tell") else None
                    blob = val.read()
                    if pos is not None and hasattr(val, "seek"):
                        val.seek(pos)
                    return len(blob or b"")
                except Exception:  # noqa: BLE001
                    return 0
    except Exception:  # noqa: BLE001
        return 0
    return 0


def _is_sim_chat(chat) -> bool:
    return str(chat or "").startswith("999000")


def _make_sim_wrapper(name: str, orig):
    async def wrapper(*args, **kwargs):
        # لما الغلاف يتحط على الكلاس أو على النسخة، أول وسيط هو self — بنشيله
        a = list(args)
        self_arg = None
        if a and not isinstance(a[0], (int, str)) and hasattr(a[0], "token"):
            self_arg = a.pop(0)
        args = tuple(a)
        chat = kwargs.get("chat_id")
        if chat is None and args:
            # edit_message_text(text, chat_id, message_id) — الشات هو الوسيط التاني مش الأول
            chat = args[1] if (name == "edit_message_text" and len(args) > 1) else args[0]
        if not _is_sim_chat(chat):
            if self_arg is not None:
                return await orig(self_arg, *args, **kwargs)
            return await orig(*args, **kwargs)
        rec = {"at": _now_ms(), "kind": name}
        if name in ("send_message", "edit_message_text"):
            txt = kwargs.get("text")
            if txt is None and len(args) > 1:
                txt = args[1]
            rec["text"] = str(txt)[:1500]
            rec["len"] = len(str(txt or ""))
            mk = kwargs.get("reply_markup")
            if mk is not None:
                rows = []
                for row in (getattr(mk, "keyboard", None) or []):
                    line = []
                    for btn in row:
                        line.append({"t": getattr(btn, "text", ""),
                                     "cb": getattr(btn, "callback_data", None),
                                     "url": getattr(btn, "url", None),
                                     "style": getattr(btn, "style", None)})
                    rows.append(line)
                rec["markup"] = rows
        elif name in ("send_photo", "send_video", "send_document", "send_animation",
                      "send_audio", "send_voice"):
            key = name.split("_", 1)[1]
            f = kwargs.get(key)
            if f is None and len(args) > 1:
                f = args[1]
            rec["bytes"] = _input_size(f)
            rec["caption"] = str(kwargs.get("caption") or "")[:300]
            rec["duration"] = kwargs.get("duration")
            rec["file"] = f if isinstance(f, str) else type(f).__name__
            try:
                os.makedirs(SIM_MEDIA_DIR, exist_ok=True)
                ext = {"send_video": "mp4", "send_photo": "jpg", "send_document": "bin",
                       "send_animation": "mp4", "send_audio": "mp3", "send_voice": "ogg"}.get(name, "bin")
                dest = os.path.join(SIM_MEDIA_DIR, "%d-%d.%s" % (_now_ms(), os.getpid(), ext))
                if isinstance(f, str) and os.path.exists(f):
                    import shutil as _sh  # noqa: PLC0415
                    _sh.copyfile(f, dest)
                elif hasattr(f, "read"):
                    pos = f.tell() if hasattr(f, "tell") else None
                    blob = f.read()
                    if pos is not None and hasattr(f, "seek"):
                        f.seek(pos)
                    with open(dest, "wb") as fh:
                        fh.write(blob or b"")
                    rec["bytes"] = len(blob or b"")
                if os.path.exists(dest):
                    rec["saved"] = os.path.basename(dest)
                    rec["saved_bytes"] = os.path.getsize(dest)
            except Exception as exc:  # noqa: BLE001
                rec["save_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
        _sim_add(rec)
        return _SimMsg(chat, message_id=1)

    return wrapper


def _install_sim_capture(bot) -> None:
    if bot is None:
        return
    try:
        names = ("send_message", "send_photo", "send_video", "send_animation", "send_document",
                 "send_audio", "send_voice", "send_media_group", "send_chat_action",
                 "edit_message_text", "edit_message_reply_markup", "delete_message",
                 "answer_callback_query", "send_message_draft",
                 "send_rich_message", "send_rich_message_draft")
        done = 0
        cls = type(bot)
        for name in names:
            orig = getattr(cls, name, None) or getattr(bot, name, None)
            if orig is None:
                continue
            if getattr(orig, "_sim_wrapped", False):
                wrapper = orig
            else:
                wrapper = _make_sim_wrapper(name, orig)
                try:
                    wrapper._sim_wrapped = True
                except Exception:  # noqa: BLE001
                    pass
                # على الكلاس: أي نسخة من البوت بتتعترض، مش النسخة اللي اتظبطت بس
                setattr(cls, name, wrapper)
                done += 1
            # وكمان على النسخة نفسها: الكود اللي بينادي bot.send_message يلاقي الغلاف
            try:
                setattr(bot, name, wrapper.__get__(bot, cls))
            except Exception:  # noqa: BLE001
                pass
        SIM["installed"] = True
        log("sim capture installed on %s.%d methods (chat %s)"
            % (cls.__name__, done, SIM_CHAT_ID))
    except Exception as exc:  # noqa: BLE001
        log("sim capture failed: %s: %s" % (type(exc).__name__, exc))


@app.get("/api/selftest/say")
@require_api_key
def api_selftest_say():
    """يشغّل مسار البوت الحقيقي على رسالة نصية من محادثة اختبار ويسجّل كل اللي كان هيتبعت."""
    text = (request.args.get("t") or "").strip()
    if not text:
        return jsonify(ok=False, error="اكتب t"), 400
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    if bot is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    _install_sim_capture(bot)
    try:
        wait = min(115.0, float(request.args.get("wait") or 60))
    except Exception:  # noqa: BLE001
        wait = 60.0
    try:
        uid = int(request.args.get("uid") or SIM_CHAT_ID)
    except Exception:  # noqa: BLE001
        uid = SIM_CHAT_ID
    _sim_clear()
    SIM["running"] = True
    payload_pre = {"message": {"chat": {"id": uid, "type": "private"},
                               "from": {"id": uid}, "text": text}}
    try:  # نفس المسار السريع اللي في الويبهوك — الاختبار يمشي على الكود الحقيقي
        if (_channel_fast_path(bot, _holder["ai"], payload_pre.get("message") or {})
                or _show_site_fast_path(bot, _holder["ai"], payload_pre.get("message") or {})
                or _edit_fast_path(bot, _holder["ai"], payload_pre.get("message") or {})):
            return jsonify(ok=True, ms=0, error="", chat_id=payload_pre.get("message", {}).get("chat", {}).get("id"),
                           installed=SIM["installed"], events=_sim_read(0))
    except Exception as _exc:  # noqa: BLE001
        app.logger.error("sim channel fast path failed: %s: %s",
                         type(_exc).__name__, str(_exc)[:200])
        app.logger.exception("sim channel fast path traceback")
    payload = {"update_id": int(time.time()) % 2147483000,
               "message": {"message_id": 1, "date": int(time.time()),
                           "chat": {"id": uid, "type": "private", "first_name": "Test"},
                           "from": {"id": uid, "is_bot": False, "first_name": "Test",
                                    "language_code": "ar"},
                           "text": text}}
    t0 = time.time()
    err = ""
    try:
        from telebot.types import Update  # noqa: PLC0415
        upd = Update.de_json(payload)
        fut = asyncio.run_coroutine_threadsafe(bot.process_new_updates([upd]), loop)
        fut.result(timeout=wait)
    except Exception as exc:  # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    finally:
        SIM["running"] = False
    return jsonify(ok=not err, ms=int((time.time() - t0) * 1000), error=err,
                   chat_id=uid, installed=SIM["installed"], events=_sim_read(0))


@app.get("/api/selftest/gatecheck")
@require_api_key
def api_selftest_gatecheck():
    """فحص منطق بوابة الاشتراك بردود تليجرام وهمية: ?status=member&member=1&mode=error&twice=1"""
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    ai = _holder.get("ai")
    if bot is None or loop is None or ai is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    status = (request.args.get("status") or "member").strip()
    member_flag = (request.args.get("member") or "") in ("1", "true", "yes")
    mode = (request.args.get("mode") or "").strip()
    twice = bool(request.args.get("twice"))

    async def go():
        ai.must_join_save([{"id": "-1001234567890", "title": "قناة فحص", "handle": "testchan"}])
        orig = bot.get_chat_member
        calls = {"n": 0}

        class FakeMember:
            pass

        async def fake(chat_id, user_id, *args, **kwargs):
            calls["n"] += 1
            if mode == "error":
                raise RuntimeError("simulated network failure")
            m = FakeMember()
            m.status = status
            m.is_member = member_flag
            return m

        bot.get_chat_member = fake
        try:
            ok, missing, unknown = await ai._joined_all(bot, 999000111)
            out = {"ok_join": ok, "missing": len(missing), "unknown": unknown, "calls": calls["n"]}
            if twice:
                calls["n"] = 0
                fast1 = await ai._joined_all_fast(bot, 999000111)
                await asyncio.sleep(1.5)
                calls["n"] = 0
                fast2 = await ai._joined_all_fast(bot, 999000111)
                out["fast_first"] = list(fast1[:2])
                out["fast_second"] = list(fast2[:2])
                out["calls_second"] = calls["n"]
            return out
        finally:
            bot.get_chat_member = orig
            ai.must_join_save([])

    try:
        res = asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=60)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:160])), 502
    return jsonify(ok=True, status=status, member=member_flag, mode=mode, **res)


@app.get("/api/selftest/mustjoin")
@require_api_key
def api_selftest_mustjoin():
    """ضبط قنوات الاشتراك الإجباري للفحص: ?set=-100123:اسم  أو ?clear=1"""
    bot = _holder.get("bot")
    if bot is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    ai = _holder.get("ai")
    if request.args.get("clear"):
        ok = ai.must_join_save([])
        return jsonify(ok=bool(ok), channels=[])
    raw = (request.args.get("set") or "").strip()
    chans = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        cid, _, title = part.partition(":")
        chans.append({"id": cid.strip(), "title": title.strip() or cid.strip(),
                      "handle": ""})
    ok = ai.must_join_save(chans) if chans else False
    return jsonify(ok=bool(ok), channels=ai.must_join_channels())


@app.get("/api/selftest/adminchats")
@require_api_key
def api_selftest_adminchats():
    """كل شات معروف للبوت + حالة إشرافه فيه (get_chat_member على البوت نفسه)."""
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    if bot is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    ids: list = []
    try:
        import accounts  # noqa: PLC0415
        conn = accounts._db()
        for row in accounts._rows(conn, "SELECT id FROM channels") or []:
            if row.get("id"):
                ids.append(str(row["id"]))
        for row in accounts._rows(conn, "SELECT chat_id FROM channel_secrets") or []:
            if row.get("chat_id"):
                ids.append(str(row["chat_id"]))
        for row in accounts._rows(conn, "SELECT value FROM key_values WHERE key = ?",
                                  ("config:mustjoin",)) or []:
            try:
                data = json.loads(row.get("value") or "{}")
                for ch in (data.get("channels") or []):
                    if isinstance(ch, dict) and ch.get("id"):
                        ids.append(str(ch["id"]))
            except Exception:  # noqa: BLE001
                pass
        for row in accounts._rows(conn, "SELECT DISTINCT conversation_id FROM messages LIMIT 40") or []:
            if row.get("conversation_id"):
                ids.append(str(row["conversation_id"]))
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="db: %s" % type(exc).__name__), 500
    seen, uniq = set(), []
    for i in ids:
        if i not in seen:
            seen.add(i)
            uniq.append(i)

    async def go():
        me = await bot.get_me()
        out = []
        for cid in uniq[:40]:
            item = {"id": cid}
            try:
                chat = await bot.get_chat(int(cid)) if cid.lstrip("-").isdigit() else await bot.get_chat(cid)
                item["title"] = getattr(chat, "title", "") or getattr(chat, "username", "") or ""
                item["type"] = getattr(chat, "type", "")
                item["username"] = getattr(chat, "username", "") or ""
                try:
                    m = await bot.get_chat_member(chat.id, me.id)
                    item["bot_status"] = str(getattr(m, "status", ""))
                except Exception as exc:  # noqa: BLE001
                    item["bot_status"] = "error:" + type(exc).__name__
            except Exception as exc:  # noqa: BLE001
                item["error"] = type(exc).__name__
            out.append(item)
        return {"bot": getattr(me, "username", ""), "chats": out}

    try:
        res = asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=60)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:160])), 502
    return jsonify(ok=True, **res)


@app.get("/api/selftest/cb")
@require_api_key
def api_selftest_cb():
    """يشغّل مسار البوت الحقيقي على ضغطة زرار (callback) من محادثة اختبار."""
    data = (request.args.get("data") or "").strip()
    if not data:
        return jsonify(ok=False, error="اكتب data زي pt:buy:10"), 400
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    if bot is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    _install_sim_capture(bot)
    try:
        uid = int(request.args.get("uid") or SIM_CHAT_ID)
    except Exception:  # noqa: BLE001
        uid = SIM_CHAT_ID
    _sim_clear()
    SIM["running"] = True
    t0 = time.time()
    err = ""
    payload = {"update_id": int(time.time()) % 2147483000,
               "callback_query": {
                   "id": str(int(time.time() * 1000))[-12:],
                   "from": {"id": uid, "is_bot": False, "first_name": "Test",
                            "language_code": "ar"},
                   "chat_instance": "sim",
                   "data": data,
                   "message": {"message_id": 1, "date": int(time.time()),
                               "chat": {"id": uid, "type": "private", "first_name": "Test"},
                               "text": "…"}}}
    try:
        from telebot.types import Update  # noqa: PLC0415
        upd = Update.de_json(payload)
        fut = asyncio.run_coroutine_threadsafe(bot.process_new_updates([upd]), loop)
        fut.result(timeout=float(request.args.get("wait") or 60))
    except Exception as exc:  # noqa: BLE001
        err = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    finally:
        SIM["running"] = False
    return jsonify(ok=not err, ms=int((time.time() - t0) * 1000), error=err, uid=uid,
                   events=_sim_read(0))


@app.get("/api/selftest/sayvoice")
@require_api_key
def api_selftest_sayvoice():
    """يبعت فويس حقيقي بصوت البوت الحالي (Fish) — ?chat=&text=&style=&model="""
    import io as _io
    import urllib.request as _ur
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    ai = _holder.get("ai")
    if bot is None or loop is None or ai is None:
        return jsonify(ok=False, error="not ready"), 503
    text = (request.args.get("text") or "").strip()
    if not text:
        return jsonify(ok=False, error="اكتب text"), 400
    try:
        chat_id = int(request.args.get("chat") or 0)
    except Exception:  # noqa: BLE001
        chat_id = 0
    style = (request.args.get("style") or "").strip()
    model = (request.args.get("model") or "s2.1-pro-free").strip()
    voice = getattr(ai, "FEMALE_VOICE_DEFAULT", "")
    key = ""
    try:
        key = ai._fish_tts_key()
    except Exception:  # noqa: BLE001
        key = ""
    if not key:
        return jsonify(ok=False, error="مفتاح Fish مش موجود"), 503
    body = {"text": text, "format": "mp3", "language": "ar", "normalize": True}
    if voice:
        body["reference_id"] = voice
    if style:
        body["style"] = style
    info = {"ok": False, "voice": voice, "model": model, "style": style,
            "text_len": len(text), "http": 0, "bytes": 0, "method": ""}
    audio = b""
    for attempt in ([body, {k: v for k, v in body.items() if k != "style"}] if style else [body]):
        req = _ur.Request("https://api.fish.audio/v1/tts",
                          data=json.dumps(attempt).encode(),
                          headers={"Authorization": "Bearer " + key,
                                   "Content-Type": "application/json",
                                   "model": model})
        try:
            with _ur.urlopen(req, timeout=120) as resp:
                blob = resp.read()
                info["http"] = resp.status
        except Exception as exc:  # noqa: BLE001
            info["http"] = getattr(exc, "code", 0) or 0
            info["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            continue
        if len(blob) > 2000:
            audio = blob
            info["method"] = "fish+style" if "style" in attempt else "fish"
            break
    info["bytes"] = len(audio)
    if not audio:
        return jsonify(**info), 502
    if chat_id:
        try:
            from telebot.types import InputFile  # noqa: PLC0415
            msg = _bot_call(bot.send_voice, chat_id,
                            InputFile(_io.BytesIO(audio), "zakai.mp3"))
            info["message_id"] = getattr(msg, "message_id", None)
            info["chat_id"] = chat_id
        except Exception as exc:  # noqa: BLE001
            info["send_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            return jsonify(**info), 502
    info["ok"] = True
    return jsonify(**info)


@app.get("/api/selftest/voicegate")
@require_api_key
def api_selftest_voicegate():
    """يفحص بوابة الصوت على الشات الوهمي: ?uid=&answer= — بيرجّع اللي كان هيتبعت فعلًا."""
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    ai = _holder.get("ai")
    if bot is None or loop is None or ai is None:
        return jsonify(ok=False, error="not ready"), 503
    try:
        uid = int(request.args.get("uid") or SIM_CHAT_ID)
    except Exception:  # noqa: BLE001
        uid = SIM_CHAT_ID
    answer = (request.args.get("answer") or "تمام، وصلت.").strip()
    _install_sim_capture(bot)
    _sim_clear()
    try:
        gated = asyncio.run_coroutine_threadsafe(
            ai.voice_points_gate(bot, SIM_CHAT_ID, uid, answer, "أهلاً يا عبدو"), loop).result(timeout=20)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:160])), 502
    events = _sim_read(0)
    return jsonify(ok=True, uid=uid, gated=bool(gated), events=events,
                   balance=ai.points_api().balance(uid))


@app.get("/api/selftest/btnstyle")
@require_api_key
def api_selftest_btnstyle():
    """هل تليجرام بيقبل style جوه زرار الـinline؟ بنبعت لشات غير موجود ونقرأ نوع الخطأ."""
    import urllib.request as _ur
    out = {"lib_supports_style": False, "api_accepted": None, "http": 0, "api_error": ""}
    kb = None
    try:
        from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup  # noqa: PLC0415
        try:
            btn = InlineKeyboardButton("اختبار", callback_data="t:1", style="success")
            out["lib_supports_style"] = True
        except TypeError:
            btn = InlineKeyboardButton("اختبار", callback_data="t:1")
        mk = InlineKeyboardMarkup()
        mk.row(btn)
        kb = mk.to_dict()
        out["keyboard"] = kb
    except Exception as exc:  # noqa: BLE001
        out["lib_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:120])
    token = (os.environ.get("BOT_TOKEN") or "").strip()
    if not token:
        return jsonify(ok=False, error="no BOT_TOKEN", **out), 503
    payload = {"chat_id": 1, "text": "style probe", "reply_markup": kb}
    req = _ur.Request("https://api.telegram.org/bot%s/sendMessage" % token,
                      data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with _ur.urlopen(req, timeout=20) as resp:
            out["http"] = resp.status
            out["api_accepted"] = True
            out["body"] = resp.read().decode()[:200]
    except Exception as exc:  # noqa: BLE001
        out["http"] = getattr(exc, "code", 0) or 0
        try:
            body = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            body = str(exc)[:200]
        out["api_error"] = body
        low = body.lower()
        out["api_accepted"] = ("chat not found" in low) or ("chat_id is empty" in low)
    return jsonify(ok=True, **out)


@app.get("/api/selftest/say/events")
@require_api_key
def api_selftest_say_events():
    """الأحداث اللي اتسجلت بعد رد /api/selftest/say (للفيديو اللي بيخلص في الخلفية)."""
    since = (request.args.get("since") or "").strip()
    events = _sim_read(int(since) if since.isdigit() else 0)
    return jsonify(ok=True, count=len(events), running=SIM["running"],
                   installed=SIM["installed"], events=events)


@app.get("/api/selftest/say/media/<name>")
@require_api_key
def api_selftest_say_media(name: str):
    """تنزيل آخر ميديا اتسجلت في اختبار البوت (فيديو/صورة) عشان تتحقق منها."""
    safe = os.path.basename(name)
    path = os.path.join(SIM_MEDIA_DIR, safe)
    if not os.path.exists(path):
        return jsonify(ok=False, error="مفيش ملف بالاسم ده"), 404
    return send_file(path, as_attachment=True, download_name=safe)


@app.get("/api/selftest/last-replies")
@require_api_key
def api_selftest_last_replies():
    """آخر ردود البوت من قاعدة البيانات — قناة قياس مستقلة عن أي اعتراض إرسال."""
    try:
        uid = int(request.args.get("uid") or SIM_CHAT_ID)
    except Exception:  # noqa: BLE001
        uid = SIM_CHAT_ID
    try:
        limit = max(1, min(10, int(request.args.get("n") or 3)))
    except Exception:  # noqa: BLE001
        limit = 3
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if ai is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503

    async def _q():
        rows = await ai.ChatMessage.filter(user_id=uid, role="assistant",
                                           order_by="id DESC", limit=limit)
        out = []
        for row in rows:
            data = getattr(row, "_data", {}) or {}
            out.append({"content": str(data.get("content") or "")[:900],
                        "at": data.get("created_at")})
        return out

    try:
        replies = asyncio.run_coroutine_threadsafe(_q(), loop).result(timeout=20)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
    return jsonify(ok=True, user_id=uid, count=len(replies), replies=replies)

# ---------------------------------------------------------------------------
# تشخيص داخلي: سجل في الذاكرة + كشف أي معالج بيمسك الرسالة (بدون داشبورد)
# ---------------------------------------------------------------------------
_LOG_RING = None


def _install_log_ring() -> None:
    global _LOG_RING
    try:
        import logging as _lg
        from collections import deque as _dq
        if _LOG_RING is None:
            _LOG_RING = _dq(maxlen=800)

        class _Ring(_lg.Handler):
            def emit(self, record):
                try:
                    _LOG_RING.append("%s %s: %s" % (
                        record.levelname, record.name, record.getMessage()))
                except Exception:  # noqa: BLE001
                    pass

        root = _lg.getLogger()
        for h in list(root.handlers):
            if isinstance(h, _Ring):
                return
        rh = _Ring()
        rh.setLevel(_lg.INFO)
        root.addHandler(rh)
        root.setLevel(_lg.INFO)
        for name in list(_lg.Logger.manager.loggerDict):
            try:
                _lg.getLogger(name).setLevel(_lg.INFO)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass


_install_log_ring()


@app.get("/api/selftest/log")
@require_api_key
def api_selftest_log():
    """آخر سطور اللوج من الذاكرة — ?grep=فلتر ?n=عدد."""
    try:
        n = max(1, min(800, int(request.args.get("n") or 200)))
    except Exception:  # noqa: BLE001
        n = 200
    pat = (request.args.get("grep") or "").strip()
    lines = list(_LOG_RING or [])
    if pat:
        lines = [ln for ln in lines if pat in ln]
    return jsonify(ok=True, count=len(lines), lines=lines[-n:])


@app.get("/api/selftest/voice-timing")
@require_api_key
def api_selftest_voice_timing():
    """أرقام آخر رسالة صوتية: تحويل الصوت → الرد → توليد الصوت."""
    ai = _holder.get("ai")
    if ai is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    data = dict(getattr(ai, "VOICE_TIMING", {}) or {})
    stt = dict(getattr(ai, "STT_TIMING", {}) or {})
    last = dict(getattr(ai, "LAST_STT", {}) or {})
    return jsonify(ok=True, timing=data, stt=stt,
                   last_texts=[{"uid": k, "text": (v or {}).get("text", "")[:120]}
                               for k, v in list(last.items())[-3:]])


@app.get("/api/selftest/mem")
@require_api_key
def api_selftest_mem():
    """الذاكرة الحالية للعملية — RSS بالميجا، عشان نشوف أي خطوة بتاكل الذاكرة."""
    out = {"ok": True, "pid": os.getpid()}
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(("VmRSS:", "VmHWM:", "VmSize:")):
                    key, val = line.split(":", 1)
                    out[key] = val.strip()
    except Exception as exc:  # noqa: BLE001
        out["error"] = type(exc).__name__
    try:
        import resource  # noqa: PLC0415
        out["maxrss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
    except Exception:  # noqa: BLE001
        pass
    return jsonify(**out)


@app.get("/api/selftest/plan")
@require_api_key
def api_selftest_plan():
    """يشغّل plan_urls لوحده (بدون job وبدون Actions) — لتشخيص وقوع العملية."""
    topic = (request.args.get("topic") or "غروب على كورنيش النيل").strip()
    try:
        sec = int(request.args.get("sec") or 5)
    except Exception:  # noqa: BLE001
        sec = 5
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if ai is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    try:
        import videobig  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, step="import", error="%s: %s" % (type(exc).__name__, str(exc)[:200])), 500
    mem_before = {}
    try:
        with open("/proc/self/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(("VmRSS:", "VmHWM:")):
                    mem_before[line.split(":")[0]] = line.split(":", 1)[1].strip()
    except Exception:  # noqa: BLE001
        pass
    started = time.time()
    try:
        res = asyncio.run_coroutine_threadsafe(
            asyncio.to_thread(videobig.plan_urls, topic, sec, "",
                              None, False, (request.args.get("scene") or "")), loop).result(timeout=300)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, step="plan", error="%s: %s" % (type(exc).__name__, str(exc)[:250]),
                       seconds=round(time.time() - started, 1), mem_before=mem_before), 500
    return jsonify(ok=bool(res.get("ok")), plan=res, seconds=round(time.time() - started, 1),
                   mem_before=mem_before)


@app.get("/api/selftest/bigmodel")
@require_api_key
def api_selftest_bigmodel():
    """فحص مسار BigModel: الاستيراد + المفتاح + (اختياري) لقطة حقيقية واحدة."""
    out = {"ok": True}
    try:
        import videobig  # noqa: PLC0415
        out["import"] = "ok"
        out["available"] = bool(videobig.available())
        out["model"] = getattr(videobig, "MODEL", "")
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, step="import", error="%s: %s" % (type(exc).__name__, str(exc)[:300]))
    if not out["available"]:
        return jsonify(**out)
    if (request.args.get("run") or "") == "1":
        prompt = (request.args.get("prompt") or "a quiet Cairo street at sunset, people walking").strip()
        work = os.path.join(tempfile.gettempdir(), "bmtest")
        os.makedirs(work, exist_ok=True)
        started = time.time()
        try:
            path = videobig.shot(prompt, os.path.join(work, "t0.mp4"), deadline_seconds=300)
            VIDEO_FILES["bmtest"] = path
            out["shot"] = {"file": os.path.basename(path), "bytes": os.path.getsize(path),
                           "seconds": round(time.time() - started, 1),
                           "url": "/api/video/file/bmtest.mp4"}
        except Exception as exc:  # noqa: BLE001
            out["shot_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
            out["shot_seconds"] = round(time.time() - started, 1)
    return jsonify(**out)


@app.get("/api/selftest/provider")
@require_api_key
def api_selftest_provider():
    """نداء مزوّد واحد مباشرة بالاسم — الزمن والرد والخطأ، من غير البوت ولا تليجرام."""
    name = (request.args.get("name") or "").strip()
    text = (request.args.get("t") or "قول جملة قصيرة بالعربي").strip()
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if ai is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    mgr = getattr(ai, "manager", None)
    if mgr is None:
        return jsonify(ok=False, error="مفيش manager"), 503
    names = [name] if name else [p.name for p in mgr.ready(None)]
    out = []

    async def _one(nm):
        prov = mgr.get(nm)
        if prov is None:
            return {"name": nm, "error": "unknown"}
        started = time.time()
        try:
            text_out = await asyncio.wait_for(
                prov.chat([{"role": "user", "content": text}]), timeout=40)
            return {"name": nm, "model": getattr(prov, "model", ""),
                    "ms": int((time.time() - started) * 1000),
                    "chars": len(text_out or ""), "text": (text_out or "")[:160]}
        except Exception as exc:  # noqa: BLE001
            return {"name": nm, "model": getattr(prov, "model", ""),
                    "ms": int((time.time() - started) * 1000),
                    "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}

    async def _all():
        return [await _one(nm) for nm in names]

    try:
        rows = asyncio.run_coroutine_threadsafe(_all(), loop).result(timeout=180)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
    return jsonify(ok=True, text=text, results=rows)


@app.get("/api/selftest/extra")
@require_api_key
def api_selftest_extra():
    """حالة الإضافات (محاولات · صوت · مكتبة · تذاكر · تعديلات) لمستخدم الاختبار، مع إمكانية ضبط العدّاد."""
    ai = _holder.get("ai")
    loop = _holder.get("loop")
    if ai is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    try:
        uid = int(request.args.get("uid") or SIM_CHAT_ID)
    except Exception:  # noqa: BLE001
        uid = SIM_CHAT_ID
    set_att = request.args.get("set_att")
    out = {"ok": True, "uid": uid}

    async def _read():
        res = {}
        try:
            res["att"] = await ai.ChatSetting.fetch(uid, "att:hour") or ""
        except Exception:  # noqa: BLE001
            res["att"] = "err"
        try:
            res["voice"] = await ai.ChatSetting.fetch(uid, "voice:tts") or ""
            res["vdbg"] = await ai.ChatSetting.fetch(uid, "voice:dbg") or ""
            res["notify"] = await ai.ChatSetting.fetch(0, "tk:notify") or ""
            res["reciter"] = await ai.ChatSetting.fetch(uid, "voice:reciter") or ""
        except Exception:  # noqa: BLE001
            pass
        try:
            res["lib"] = len(await ai._lib_load(uid))
        except Exception:  # noqa: BLE001
            res["lib"] = -1
        try:
            res["tickets"] = [[t.get("id"), t.get("uid"), t.get("status")] for t in await ai._tickets_load()]
        except Exception:  # noqa: BLE001
            res["tickets"] = []
        try:
            res["tweaks"] = list(ai.TWEAKS.get("lines") or [])
        except Exception:  # noqa: BLE001
            res["tweaks"] = []
        if request.args.get("clean"):
            removed = []
            try:
                kept = []
                for item in await ai._tickets_load():
                    if ai.is_test_user(item.get("uid")):
                        removed.append(item.get("id"))
                    else:
                        kept.append(item)
                await ai._tickets_save(kept)
                res["tickets_removed"] = removed
            except Exception as exc:  # noqa: BLE001
                res["tickets_error"] = str(exc)[:120]
            try:
                db = ai.ChatSetting.db()
                test_ids = sorted(getattr(ai, "TEST_IDS", set()) | {999000111, 777000123})
                marks = ",".join(str(int(x)) for x in test_ids)
                cur = await db.execute(
                    "DELETE FROM chat_settings WHERE chat_id IN (%s) OR (chat_id > 0 AND chat_id < 100000000)"
                    % marks)
                res["settings_deleted"] = getattr(cur, "rowcount", None)
            except Exception as exc:  # noqa: BLE001
                res["settings_error"] = str(exc)[:120]
            try:
                await ai.KeyValue.put("tweaks:active", "[]")
                await ai.KeyValue.put("tweaks:log", "[]")
                res["tweaks_reset"] = True
            except Exception as exc:  # noqa: BLE001
                res["tweaks_error"] = str(exc)[:120]
        if set_att is not None:
            try:
                bucket = time.strftime("%Y-%m-%dT%H", time.gmtime())
                await ai.ChatSetting.put(uid, "att:hour", "%s:%d" % (bucket, int(set_att)))
                res["att_set"] = int(set_att)
            except Exception as exc:  # noqa: BLE001
                res["att_set_error"] = str(exc)[:120]
        return res

    try:
        fut = asyncio.run_coroutine_threadsafe(_read(), loop)
        out.update(fut.result(timeout=15))
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:160])), 500
    return jsonify(**out)


@app.get("/api/selftest/dispatch")
@require_api_key
def api_selftest_dispatch():
    """أي معالج رسايل بيمسك النص ده فعلًا؟ بيرجّع الملف والسطر لكل معالج مطابق."""
    text = (request.args.get("t") or "").strip()
    if not text:
        return jsonify(ok=False, error="اكتب t"), 400
    try:
        uid = int(request.args.get("uid") or SIM_CHAT_ID)
    except Exception:  # noqa: BLE001
        uid = SIM_CHAT_ID
    bot = _holder.get("bot")
    if bot is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    payload = {"update_id": int(time.time()) % 2147483000,
               "message": {"message_id": 1, "date": int(time.time()),
                           "chat": {"id": uid, "type": "private", "first_name": "Test"},
                           "from": {"id": uid, "is_bot": False, "first_name": "Test",
                                    "language_code": "ar"},
                           "text": text}}
    try:
        from telebot.types import Update  # noqa: PLC0415
        msg = Update.de_json(payload).message
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
    matches = []
    for idx, h in enumerate(getattr(bot, "message_handlers", []) or []):
        f = (h or {}).get("filters") or {}
        ok = True
        why = ""
        ct = f.get("content_types")
        if ct and msg.content_type not in ct:
            ok, why = False, "content_type"
        fn = f.get("func")
        if ok and fn:
            try:
                ok = bool(fn(msg))
                why = "" if ok else "func_false"
            except Exception as exc:  # noqa: BLE001
                ok, why = False, "func_err:%s" % type(exc).__name__
        if ok:
            cb = getattr((h or {}).get("function"), "__code__", None)
            matches.append({"index": idx,
                            "file": (cb.co_filename.split("/")[-1] if cb else ""),
                            "line": (cb.co_firstlineno if cb else 0),
                            "name": getattr((h or {}).get("function"), "__name__", "")})
    return jsonify(ok=True, total_handlers=len(getattr(bot, "message_handlers", []) or []),
                   matches=matches)


# ------------------------------------------------------------------ video jobs
VIDEO_QUEUE: dict = {}
VIDEO_FILES: dict = {}
VIDEO_IMG_FILES: dict = {}


@app.get("/api/video/file/<job>.mp4")
def video_mp4_api_video_file(job: str):
    """ملف الفيديو اللي وصل من الـrunner (للفحص والتحميل)."""
    if not _video_key_ok():
        abort(401)
    path = VIDEO_FILES.get(job)
    if not path or not os.path.exists(path):
        abort(404)
    return send_file(path, mimetype="video/mp4", as_attachment=False,
                     download_name="zakai_%s.mp4" % job)


def _video_key_ok() -> bool:
    if not API_KEY:
        return True
    supplied = (request.args.get("key") or request.headers.get("X-API-Key") or "").strip()
    return supplied == API_KEY


@app.get("/api/video/img/<job>/<int:idx>.jpg")
def api_video_img(job: str, idx: int):
    """صورة مشهد للـrunner — متخزنة في القاعدة وقت تجهيز الطلب."""
    try:
        import asyncio  # noqa: PLC0415
        import base64  # noqa: PLC0415
        ai = _holder.get("ai")
        loop = _holder.get("loop")
        if ai is None or loop is None:
            abort(503)
        path = VIDEO_IMG_FILES.get((job, idx))
        if not path or not os.path.exists(path):
            abort(404)
        return send_file(path, mimetype="image/jpeg")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        log("video img failed: %s" % type(sys.exc_info()[1]).__name__)
        abort(404)


I2V = {}


@app.get("/api/selftest/i2v")
@require_api_key
def api_selftest_i2v():
    prompt = (request.args.get("prompt") or
              "a white ceramic cup of dark coffee on a wooden table, morning light").strip()
    motion = (request.args.get("motion") or "steam rising slowly, camera slowly pushes in").strip()
    if I2V.get("running"):
        return jsonify(ok=False, error="busy", state=dict(I2V))
    I2V.clear()
    I2V.update({"running": True, "started": int(time.time()), "prompt": prompt, "motion": motion})

    def work():
        try:
            import videobig  # noqa: PLC0415
            import ai_bot  # noqa: PLC0415
            ai = _holder.get("ai")
            loop = _holder.get("loop")
            if ai is None or loop is None:
                raise RuntimeError("bot not ready")
            t0 = time.time()
            raw = asyncio.run_coroutine_threadsafe(
                ai_bot.generate_image(prompt, width=1080, height=1920), loop).result(timeout=150)
            data = raw if isinstance(raw, (bytes, bytearray)) else bytes(raw)
            img_path = os.path.join(tempfile.gettempdir(), "i2v_first.jpg")
            with open(img_path, "wb") as fh:
                fh.write(data)
            VIDEO_IMG_FILES[("i2v", 0)] = img_path
            I2V["image_bytes"] = len(data)
            I2V["image_seconds"] = round(time.time() - t0, 1)
            base = (os.environ.get("PUBLIC_URL") or "https://ai-bot-xxif.onrender.com").rstrip("/")
            img_url = "%s/api/video/img/i2v/0.jpg" % base
            I2V["image_url"] = img_url
            t1 = time.time()
            out = os.path.join(tempfile.gettempdir(), "i2v_clip.mp4")
            path = videobig.shot(motion, out, deadline_seconds=300, image_url=img_url)
            VIDEO_FILES["i2v"] = path
            I2V["clip_bytes"] = os.path.getsize(path)
            I2V["clip_seconds"] = round(time.time() - t1, 1)
            I2V["clip_url"] = "/api/video/file/i2v.mp4"
            I2V["ok"] = True
        except Exception as exc:  # noqa: BLE001
            I2V["ok"] = False
            I2V["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:220])
        finally:
            I2V["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return jsonify(ok=True, started=True, state=dict(I2V))


@app.get("/api/selftest/i2v/status")
@require_api_key
def api_selftest_i2v_status():
    return jsonify(state=dict(I2V))


HF_BASE = "https://upsampler-wan-2-2-5b-video.hf.space"
HF = {}


def _hf_headers():
    tok = (os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN") or "").strip()
    h = {"Content-Type": "application/json"}
    if tok:
        h["Authorization"] = "Bearer " + tok
    return h


@app.get("/api/selftest/hf")
@require_api_key
def api_selftest_hf():
    if HF.get("running"):
        return jsonify(ok=False, error="busy", state=dict(HF))
    prompt = (request.args.get("motion") or "steam rising slowly, camera pushes in slowly").strip()
    src = (request.args.get("img") or "").strip()
    HF.clear()
    HF.update({"running": True, "started": int(time.time())})

    def work():
        try:
            import base64  # noqa: PLC0415
            path = VIDEO_IMG_FILES.get(("i2v", 0)) if not src else src
            if not path or not os.path.exists(path):
                raise RuntimeError("no source image")
            with open(path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode()
            HF["image_bytes"] = os.path.getsize(path)
            payload = {"data": [
                {"url": "data:image/jpeg;base64," + b64, "meta": {"_type": "gradio.FileData"}},
                prompt, 720, 1280,
                "blurry, low quality, watermark, text", 5, 0.0, 4, 42, True]}
            t0 = time.time()
            req = urllib.request.Request(HF_BASE + "/gradio_api/call/generate_video",
                                         data=json.dumps(payload).encode(),
                                         headers=_hf_headers(), method="POST")
            with urllib.request.urlopen(req, timeout=120) as resp:
                eid = json.loads(resp.read().decode()).get("event_id")
            HF["event_id"] = eid
            HF["submit_seconds"] = round(time.time() - t0, 1)
            if not eid:
                raise RuntimeError("no event id")
            out = None
            deadline = time.time() + 300
            with urllib.request.urlopen(
                    urllib.request.Request(HF_BASE + "/gradio_api/call/generate_video/" + eid,
                                           headers=_hf_headers()), timeout=300) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        data = json.loads(line[5:].strip())
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(data, list) and data and isinstance(data[0], dict):
                        v = data[0].get("video") or data[0]
                        out = (v or {}).get("url") if isinstance(v, dict) else None
                        if out:
                            break
                    if time.time() > deadline:
                        break
            HF["generate_seconds"] = round(time.time() - t0, 1)
            if not out:
                raise RuntimeError("no video url in stream")
            local = os.path.join(tempfile.gettempdir(), "hf_clip.mp4")
            urllib.request.urlretrieve(out, local)
            VIDEO_FILES["hftest"] = local
            HF["clip_bytes"] = os.path.getsize(local)
            HF["clip_url"] = "/api/video/file/hftest.mp4"
            HF["ok"] = True
        except Exception as exc:  # noqa: BLE001
            HF["ok"] = False
            HF["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:220])
        finally:
            HF["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return jsonify(ok=True, started=True, state=dict(HF))


@app.get("/api/selftest/hf/status")
@require_api_key
def api_selftest_hf_status():
    return jsonify(state=dict(HF))


@app.get("/api/selftest/paycard")
@require_api_key
def api_selftest_paycard():
    """يفحص مسار إشعار الأدمن: بيبعت كارت دفعة موجودة (أو تجريبية) ويرجّع النتيجة."""
    import ai_bot  # noqa: PLC0415
    import commerce  # noqa: PLC0415
    pid = (request.args.get("pid") or "").strip()
    make = (request.args.get("make") or "") == "1"
    admin_id = 0
    try:
        admin_id = int((ai_bot.global_config or {}).get("admin_id") or 0)
    except Exception:  # noqa: BLE001
        admin_id = 0
    out = {"admin_id": admin_id, "admin_env": (os.environ.get("ADMIN_ID") or "")[:20]}
    if make and not pid:
        pid = commerce.request_payment("selftest@zakai.local", 999000111,
                                       amount_usd=float(request.args.get("usd") or 3),
                                       method="test", sender_ref="selftest",
                                       points=int(request.args.get("points") or 10))
        out["created"] = pid
    if not pid:
        return jsonify(ok=False, error="محتاج pid أو make=1", **out)
    row = commerce.payment(int(pid)) or {}
    out["payment"] = {k: row.get(k) for k in ("id", "amount_usd", "points", "status",
                                              "photo_file_id", "sender_ref", "tg_id")}
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    if bot is None or loop is None:
        out["error"] = "bot not ready"
        return jsonify(ok=False, **out)
    photo = (request.args.get("photo") or "").strip()
    started = time.time()
    try:
        # نفس دالة الإشعار الحقيقية بالظبط: صورة + كل التفاصيل + أزرار التأكيد
        res = asyncio.run_coroutine_threadsafe(
            ai_bot.admin_card(bot, int(pid), admin_id, photo), loop).result(timeout=60)
        out["card"] = res
        out["sent"] = bool(res.get("ok"))
        out["message_id"] = res.get("message_id")
        out["photo_sent"] = bool(res.get("photo_sent"))
    except Exception as exc:  # noqa: BLE001
        out["sent"] = False
        out["send_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:220])
    out["seconds"] = round(time.time() - started, 2)
    return jsonify(ok=bool(out.get("sent")), **out)


@app.get("/api/selftest/adminlink")
@require_api_key
def api_selftest_adminlink():
    """لينك دخول اللوحة للقياس — محمي بمفتاح الخدمة فقط."""
    try:
        import admin_panel  # noqa: PLC0415
        return jsonify(ok=True, link=admin_panel.admin_link())
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:160]))


@app.get("/api/video/manifest")
def api_video_manifest():
    if not _video_key_ok():
        abort(401)
    job = VIDEO_QUEUE.get((request.args.get("id") or "").strip())
    if not job:
        return jsonify(ok=False, error="no such job"), 404
    # الـrunner بيولّد الصور بنفسه: السيرفر بيبعت نص بس (مفيش صور ولا بايتات)
    return jsonify(ok=True, topic=job.get("topic"), seconds=job.get("seconds"),
                   style=job.get("style"), scenes=job.get("scenes") or [], images=[],
                   clips=job.get("clips") or [])


@app.post("/api/video/upload")
def api_video_upload():
    if not _video_key_ok():
        abort(401)
    job_id = (request.form.get("job") or "").strip()
    job = VIDEO_QUEUE.get(job_id)
    if not job:
        return jsonify(ok=False, error="no such job"), 404
    blob = b""
    for _name in request.files:
        blob = request.files[_name].read()
        if blob:
            break
    if len(blob) < 20000:
        VIDEO_QUEUE.pop(job_id, None)
        return jsonify(ok=False, error="empty video"), 400
    path = os.path.join(tempfile.gettempdir(), "zakai_video_%s.mp4" % job_id)
    with open(path, "wb") as fh:
        fh.write(blob)
    log("video received: %s %d bytes" % (job_id, len(blob)))
    chat_id = job.get("chat_id")
    ok = False
    try:
        import asyncio  # noqa: PLC0415
        from telebot.types import InputFile  # noqa: PLC0415
        loop = _holder.get("loop")
        bot = _holder.get("bot")
        if loop is not None and bot is not None and chat_id:
            fut = asyncio.run_coroutine_threadsafe(
                bot.send_video(chat_id, InputFile(path, "zakai.mp4"),
                               caption=("فيديوك جاهز — %d ثانية. عايز تعديل؟ قوللي."
                                        % int(job.get("seconds") or 0)),
                               duration=int(job.get("seconds") or 0), width=1080, height=1920),
                loop)
            fut.result(timeout=120)
            ok = True
    except Exception as exc:  # noqa: BLE001
        log("video send failed: %s: %s" % (type(exc).__name__, str(exc)[:140]))
    VIDEO_FILES[job_id] = path
    VIDEO_QUEUE.pop(job_id, None)
    return jsonify(ok=True, sent=ok, bytes=len(blob))


async def video_prepare(job_id: str, topic: str, seconds: int, style: str,
                        chat_id: int, uid: int) -> None:
    """تجهيز مشاهد + صور الطلب (في الخلفية) وبعدها dispatch لـActions — مفيش رندر هنا."""
    import ai_bot  # noqa: PLC0415
    mgr = getattr(ai_bot, "manager", None)
    scenes = []
    try:
        if mgr is not None:
            prompt = (
                "اكتب ٦ مشاهد لفيديو رأسي %d ثانية عن: %s\n"
                "الستايل المطلوب: %s\n"
                'رجّع JSON بس: {"scenes":[{"text":"سطر عربي قصير (٥ كلمات)","img":"english photo prompt, 10 words"}]}\n'
                "قواعد صارمة: كل مشهد لازم يكون لقطة ملموسة فيها عنصر من الموضوع نفسه (مكوّن أو فعل أو لحظة)، "
                "والـimg يوصف بالإنجليزي: (الموضوع + الفعل + حركة الكاميرا) في ١٢–١٨ كلمة، "
                "وكل مشهد مختلف بصريًا عن التاني، ونص عربي فصيح قصير، وممنوع أي شرح خارج JSON."
                % (seconds, topic, style or "سينمائي واقعي"))
            reply = await asyncio.wait_for(mgr.chat([{"role": "user", "content": prompt}], cap=900),
                                          timeout=45)
            raw = (getattr(reply, "text", "") or "").strip()
            start, end = raw.find("{"), raw.rfind("}")
            if start >= 0 and end > start:
                try:
                    scenes = (json.loads(raw[start:end + 1]).get("scenes") or [])[:6]
                except Exception:  # noqa: BLE001
                    # JSON مقطوع: نلقط الأزواج بالـregex بدل ما نرمي الرد كله
                    pairs = re.findall(r'"text"\s*:\s*"([^"]{2,60})"\s*,\s*"img"\s*:\s*"([^"]{4,160})"', raw)
                    scenes = [{"text": a, "img": b} for a, b in pairs][:6]
    except Exception as exc:  # noqa: BLE001
        log("video scenes failed: %s: %s" % (type(exc).__name__, str(exc)[:120]))
    log("video scenes: %d first_text=%s first_img=%s" % (
        len(scenes), ((scenes[0].get("text") or "")[:40] if scenes else ""),
        ((scenes[0].get("img") or "")[:70] if scenes else "")))
    if len(scenes) < 6:
        # مشاهد مختلفة بالقالب — مش نفس اللقطة ٦ مرات
        base_txt = (topic or "فيديو").strip()
        shots = [
            ("%s — البداية" % base_txt[:26], "%s, wide establishing shot, cinematic light" % base_txt),
            ("%s" % base_txt[:30], "%s, product close up, shallow depth of field" % base_txt),
            ("التفاصيل بتفرق", "%s, macro detail shot, warm light" % base_txt),
            ("لحظة الاستخدام", "%s, hands in frame, natural light" % base_txt),
            ("من قلب المكان", "%s, interior atmosphere, soft light" % base_txt),
            ("اطلب دلوقتي", "%s, clean hero shot, bright background" % base_txt),
        ]
        scenes = [{"text": t, "img": i} for t, i in shots]
    # كليبات متحركة حقيقية من BigModel — المشاهد بتتولّد على السيرفر والـrunner بيركّب بس
    clips = []
    try:
        import videobig  # noqa: PLC0415
        import ai_bot  # noqa: PLC0415
        base = (os.environ.get("PUBLIC_URL") or "https://ai-bot-xxif.onrender.com").rstrip("/")
        _prompts = [str((sc or {}).get("img") or (sc or {}).get("text") or "").strip() for sc in scenes]
        _prompts = [x for x in _prompts if x][:6]
        imgs = []
        for _i, _pr in enumerate(_prompts):
            try:
                _raw = await ai_bot.generate_image(_pr, width=1080, height=1920)
                _data = _raw if isinstance(_raw, (bytes, bytearray)) else bytes(_raw)
                _p = os.path.join(tempfile.gettempdir(), "vimg_%s_%d.jpg" % (job_id, _i))
                with open(_p, "wb") as _fh:
                    _fh.write(_data)
                VIDEO_IMG_FILES[(job_id, _i)] = _p
                imgs.append("%s/api/video/img/%s/%d.jpg" % (base, job_id, _i))
                log("video image %d/%d: %d bytes" % (_i + 1, len(_prompts), len(_data)))
            except Exception as _exc:  # noqa: BLE001
                log("video image %d failed: %s" % (_i + 1, type(_exc).__name__))
        if imgs:
            _motions = ["slow cinematic camera push in, natural motion, no text"] * len(imgs)
            plan = await asyncio.to_thread(videobig.plan_i2v, imgs, _motions, "1080x1920")
            clips = list(plan.get("clips") or [])
            log("video i2v clips: %d/%d in %ss" % (len(clips), len(imgs), plan.get("elapsed")))
    except Exception as exc:  # noqa: BLE001
        log("video clips error: %s: %s" % (type(exc).__name__, str(exc)[:140]))
    job = VIDEO_QUEUE.get(job_id) or {}
    job.update({"topic": topic, "seconds": seconds, "style": style,
                "scenes": [{"text": sc.get("text") or "", "img": sc.get("img") or ""} for sc in scenes],
                "clips": clips,
                "chat_id": chat_id, "uid": uid})
    VIDEO_QUEUE[job_id] = job
    # الصور بتتولد على الـrunner — السيرفر بيبعت نص المشاهد بس
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    repo = os.environ.get("GITHUB_REPO", "").strip()
    branch = os.environ.get("GITHUB_BRANCH", "main").strip() or "main"
    if not token or not repo:
        log("video dispatch skipped: missing GITHUB_TOKEN/GITHUB_REPO")
        return
    url = "https://api.github.com/repos/%s/actions/workflows/video.yml/dispatches" % repo
    body = json.dumps({"ref": branch, "inputs": {"job": job_id}}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "ai-bot-video",
    })
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            log("video dispatch ok: %s job=%s" % (resp.status, job_id))
    except Exception as exc:  # noqa: BLE001
        log("video dispatch failed: %s: %s" % (type(exc).__name__, str(exc)[:160]))


def video_request(chat_id: int, uid: int, topic: str, seconds: int = 30,
                  style: str = "") -> str:
    """فيديو حقيقي محلي (صور + تعليق صوتي + ffmpeg) وإلا مسار GitHub القديم."""
    ai = _holder.get("ai")
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    # المسار المحلي هو الافتراضي لأنه بيسلّم mp4 فعلي. مسار GitHub يشتغل بس لو
    # VIDEO_ENGINE=gh صريح، وأي فشل محلي بيرجع للمسار القديم بدل ما يسيبه وعد.
    _engine = (os.environ.get("VIDEO_ENGINE") or "local").strip().lower()
    if _engine != "gh" and ai is not None and bot is not None and loop is not None \
            and hasattr(ai, "video_job"):
        async def _run_local() -> None:
            try:
                await ai.video_job(bot, chat_id, uid, topic, None)
            except Exception as exc:  # noqa: BLE001
                log("local video failed: %s: %s" % (type(exc).__name__, str(exc)[:160]))

        asyncio.run_coroutine_threadsafe(_run_local(), loop)
        return "تمام، بعمل الفيديو دلوقتي — هياخد حوالي دقيقة وأبعتهولك."
    job_id = "%d%s" % (int(time.time()), secrets.token_hex(3))
    VIDEO_QUEUE[job_id] = {"topic": topic, "seconds": seconds, "style": style,
                           "chat_id": chat_id, "uid": uid, "scenes": []}
    loop = _holder.get("loop")
    if loop is not None:
        asyncio.run_coroutine_threadsafe(
            video_prepare(job_id, topic, seconds, style, chat_id, uid), loop)
    minutes = max(2, int(seconds / 30 * 4))
    return "بجهزه — حوالي %d دقايق وهبعتهولك هنا." % minutes


@app.get("/api/selftest/ghdispatch")
@require_api_key
def api_selftest_ghdispatch():
    """هل التوكن بيشتغل للـdispatch؟ بيرجّع كود GitHub الحرفي."""
    wf = (request.args.get("wf") or "render.yml").strip()
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    repo = os.environ.get("GITHUB_REPO", "").strip()
    branch = os.environ.get("GITHUB_BRANCH", "main").strip() or "main"
    if not token or not repo:
        return jsonify(ok=False, code=0, error="missing env",
                       has_token=bool(token), has_repo=bool(repo), repo=repo)
    url = "https://api.github.com/repos/%s/actions/workflows/%s/dispatches" % (repo, wf)
    body = json.dumps({"ref": branch, "inputs": {"job_id": "selftest-%d" % int(time.time())}}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "ai-bot-selftest",
    })
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return jsonify(ok=True, code=resp.status, repo=repo, workflow=wf, branch=branch)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode()[:300]
        except Exception:  # noqa: BLE001
            pass
        return jsonify(ok=False, code=exc.code, repo=repo, workflow=wf, branch=branch, error=detail)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, code=0, repo=repo, workflow=wf, error="%s: %s" % (type(exc).__name__, str(exc)[:200]))


@app.get("/api/selftest/probe")
@require_api_key
def api_selftest_probe():
    """قرارات النية على نص معيّن — من غير أي إرسال ولا شبكة."""
    text = (request.args.get("t") or "").strip()
    ai = _holder.get("ai")
    if ai is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    out = {}
    for name in ("_image_request", "is_capability_question", "is_balance_question",
                 "is_self_probe", "is_override", "wants_video", "detect_content_kind",
                 "is_video_status_question", "looks_arabic", "_wants_story", "_wants_voice",
                 "_looks_build"):
        fn = getattr(ai, name, None)
        if fn is None:
            continue
        try:
            out[name] = fn(text)
        except Exception as exc:  # noqa: BLE001
            out[name] = "ERR:%s" % type(exc).__name__
    import shutil as _sh  # noqa: PLC0415
    env = {k: bool(os.environ.get(k)) for k in
           ("BIGMODEL_API_KEY", "ZHIPU_API_KEY", "HF_TOKEN", "GEMINI_API_KEY",
            "CLOUDFLARE_API_TOKEN", "GROQ_API_KEY")}
    return jsonify(ok=True, text=text, decisions=out,
                   ffmpeg=_sh.which("ffmpeg") or "", env=env)


@app.get("/api/selftest/timing")
@require_api_key
def api_selftest_timing():
    """علامات الزمن من آخر رسالة اختبار: كل مرحلة بالمللي ثانية. ?clear=1 يمسح."""
    path = "/tmp/zakai_timing.jsonl"
    rows = []
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:  # noqa: BLE001
                        continue
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
    if (request.args.get("clear") or "") in ("1", "true"):
        try:
            open(path, "w", encoding="utf-8").close()
        except Exception:  # noqa: BLE001
            pass
    return jsonify(ok=True, count=len(rows), marks=rows[-60:])


@app.get("/api/selftest/video")
@require_api_key
def api_selftest_video():
    """يشغّل مسار الفيديو الحقيقي جوه البوت (بدون بوابة النقاط) ويسجّل اللي بيتبعت."""
    topic = (request.args.get("topic") or "").strip() or "فيديو قصير"
    try:
        sec = int(request.args.get("sec") or 10)
    except Exception:  # noqa: BLE001
        sec = 10
    bot = _holder.get("bot")
    loop = _holder.get("loop")
    if bot is None or loop is None:
        return jsonify(ok=False, error="البوت لسه بيقوم"), 503
    _install_sim_capture(bot)
    _sim_clear()
    try:
        import videomake  # noqa: PLC0415

        async def _run():
            try:
                await videomake.flow_go(bot, SIM_CHAT_ID, SIM_CHAT_ID,
                                        {"topic": topic, "duration": str(sec),
                                         "style": "realistic", "size": "1024:1024"}, None)
            except Exception as exc:  # noqa: BLE001
                _sim_add({"kind": "error",
                          "text": "%s: %s" % (type(exc).__name__, str(exc)[:200])})

        asyncio.run_coroutine_threadsafe(_run(), loop)
    except Exception as exc:  # noqa: BLE001
        return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
    return jsonify(ok=True, started=True, chat_id=SIM_CHAT_ID, topic=topic, sec=sec)


@app.post("/api/image")
@require_api_key
def api_image():
    try:
        ai = ensure_ai()
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر تحميل مولد الصور: {type(exc).__name__}: {exc}"), 503

    payload = request.get_json(force=True, silent=True) or {}
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        return jsonify(ok=False, error="اكتب وصف الصورة أولًا"), 400
    try:
        width = max(256, min(1536, int(payload.get("width") or 1024)))
        height = max(256, min(1536, int(payload.get("height") or 1024)))
        seed = payload.get("seed")
        seed = int(seed) if seed not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify(ok=False, error="خيارات الصورة غير صحيحة"), 400

    provider = ai.manager.get("pollinations")
    if provider is None:
        return jsonify(ok=False, error="مولد الصور غير متاح الآن"), 503
    # الطلب العربي لازم يتحوّل إنجليزي قبل ما يروح للمولّد، وإلا بيرجع صورة عشوائية
    prompt_en = prompt
    if re.search(r"[\u0600-\u06FF]", prompt):
        # 1) قاموس الكلمات الشائعة — فوري ومضمون ومحتاجش أي مزوّد
        try:
            gloss = getattr(ai, "gloss_translate", None)
            if gloss is not None:
                prompt_en = (gloss(prompt) or prompt).strip() or prompt
        except Exception as exc:  # noqa: BLE001
            log(f"image gloss failed: {type(exc).__name__}: {exc}")
        # 2) لو لسه فيه عربي، نجرب الموديل (بيحسّن الترجمة لو شغال)
        if re.search(r"[\u0600-\u06FF]", prompt_en):
            try:
                translate = getattr(ai, "image_prompt_en", None)
                if translate is not None:
                    import concurrent.futures as _cf

                    with _cf.ThreadPoolExecutor(max_workers=1) as pool:
                        better = (pool.submit(asyncio.run, translate(prompt)).result(timeout=20)
                                  or "").strip()
                    if better and not re.search(r"[\u0600-\u06FF]", better):
                        prompt_en = better
            except Exception as exc:  # noqa: BLE001
                log(f"image prompt translate skipped: {type(exc).__name__}: {exc}")
    if not prompt_en:
        prompt_en = prompt
    url = provider.image(prompt_en, width=width, height=height, seed=seed)
    return jsonify(ok=True, url=url, prompt_used=prompt_en[:300])


@app.get("/api/projects")
@require_api_key
def api_projects():
    projects = []
    for project in sorted(WORKSPACE.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if project.is_dir():
            files = sum(1 for p in project.rglob("*") if p.is_file())
            projects.append({"id": project.name, "name": project.name, "files": files})
    return jsonify(ok=True, workspace=str(WORKSPACE), projects=projects)


@app.post("/api/projects")
@require_api_key
def api_project_create():
    payload = request.get_json(force=True, silent=True) or {}
    name = str(payload.get("name") or "مشروع-جديد").strip()
    project_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", name, flags=re.UNICODE).strip("-").lower()
    project_id = re.sub(r"^-+|-+$", "", project_id) or "project"
    project = safe_project(project_id)
    if project is None:
        return jsonify(ok=False, error="اسم المشروع غير صالح"), 400
    project.mkdir(parents=True, exist_ok=True)

    files = payload.get("files")
    if isinstance(files, dict):
        for relative, content in files.items():
            target = safe_project_file(project, relative)
            if target is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")
    elif not any(project.iterdir()):
        (project / "index.html").write_text(
            "<!doctype html>\n<html lang=\"ar\" dir=\"rtl\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width\"><title>"
            + name
            + "</title></head><body><h1>"
            + name
            + "</h1></body></html>\n",
            encoding="utf-8",
        )
    return jsonify(ok=True, project={"id": project_id, "name": name})


@app.get("/api/projects/<project_id>/files")
@require_api_key
def api_project_files(project_id):
    project = safe_project(project_id)
    if project is None or not project.exists():
        return jsonify(ok=False, error="المشروع غير موجود"), 404
    files = []
    for path in sorted(project.rglob("*")):
        if path.is_file():
            relative = path.relative_to(project).as_posix()
            if path.stat().st_size <= 2_000_000:
                files.append({"path": relative, "size": path.stat().st_size,
                              "content": path.read_text(encoding="utf-8", errors="replace")})
    return jsonify(ok=True, project=project.name, files=files)


@app.post("/api/projects/<project_id>/files")
@require_api_key
def api_project_save(project_id):
    project = safe_project(project_id)
    if project is None:
        return jsonify(ok=False, error="المشروع غير صالح"), 400
    payload = request.get_json(force=True, silent=True) or {}
    relative = str(payload.get("path") or "")
    target = safe_project_file(project, relative)
    if target is None:
        return jsonify(ok=False, error="مسار الملف غير صالح"), 400
    content = payload.get("content")
    if not isinstance(content, str):
        return jsonify(ok=False, error="المحتوى يجب أن يكون نصًا"), 400
    project.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return jsonify(ok=True, path=target.relative_to(project).as_posix())


@app.get("/preview/<project_id>")
@app.get("/preview/<project_id>/")
@app.get("/preview/<project_id>/<path:relative>")
def api_project_preview(project_id, relative="index.html"):
    project = safe_project(project_id)
    relative = relative or "index.html"
    target = safe_project_file(project, relative) if project else None
    if target is None:
        abort(404)
    if target.is_dir():
        target = target / "index.html"
    if not target.exists():
        abort(404)
    return send_file(str(target))


@app.post("/api/projects/<project_id>/generate")
@require_api_key
def api_project_generate(project_id):
    project = safe_project(project_id)
    if project is None:
        return jsonify(ok=False, error="المشروع غير صالح"), 400
    payload = request.get_json(force=True, silent=True) or {}
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        return jsonify(ok=False, error="اكتب وصف التطبيق"), 400
    try:
        ai = ensure_ai()
        instruction = (
            "أنشئ موقعًا ويبًا متكاملًا عربيًا. أعد JSON فقط بالشكل "
            "{\"files\":{\"index.html\":\"...\",\"styles.css\":\"...\",\"script.js\":\"...\"}} "
            "بدون Markdown ودون أي شرح خارج JSON. "
            "المطلوب: " + prompt
        )
        loop = _holder["loop"]
        if loop is not None and loop.is_running():
            result = asyncio.run_coroutine_threadsafe(
                ai.manager.chat([{"role": "user", "content": instruction}]), loop
            ).result(timeout=180)
            text = result.text
        else:
            text = asyncio.run(ai.manager.chat([{"role": "user", "content": instruction}])).text
        match = re.search(r"\{[\s\S]*\}", text)
        data = json.loads(match.group(0) if match else text)
        files = data.get("files")
        if not isinstance(files, dict) or not files:
            raise ValueError("لم يرجع الذكاء تنسيق ملفات صحيحًا")
        project.mkdir(parents=True, exist_ok=True)
        written = []
        for relative, content in files.items():
            target = safe_project_file(project, relative)
            if target is None or not isinstance(content, str):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(target.relative_to(project).as_posix())
        return jsonify(ok=True, files=written, preview=f"/preview/{project.name}/")
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر إنشاء التطبيق: {type(exc).__name__}: {exc}"), 502


@app.post("/api/video")
@require_api_key
def api_video():
    payload = request.get_json(force=True, silent=True) or {}
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        return jsonify(ok=False, error="اكتب وصف الفيديو"), 400
    project_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(payload.get("project") or "video")).strip("-").lower() or "video"
    project = safe_project(project_id)
    if project is None:
        return jsonify(ok=False, error="اسم المشروع غير صالح"), 400
    project.mkdir(parents=True, exist_ok=True)
    html = f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>فيديو مولد</title>
<style>body{{margin:0;background:#090b10;color:white;font-family:Tahoma;overflow:hidden}}canvas{{width:100vw;height:100vh}}button{{position:fixed;z-index:2}}</style></head>
<body><button id="record">بدء التسجيل والتصدير</button><canvas id="canvas" width="1280" height="720"></canvas>
<script>
const c=document.querySelector('#canvas'),x=c.getContext('2d'),prompt={json.dumps(prompt)};
let i=0, frames=0;
function draw(){{
 const g=x.createLinearGradient(0,0,c.width,c.height);g.addColorStop(0,'#181b46');g.addColorStop(1,'#7c3aed');
 x.fillStyle=g;x.fillRect(0,0,c.width,c.height);x.fillStyle='rgba(255,255,255,.12)';
 for(let n=0;n<24;n++){{x.beginPath();x.arc((n*113+frames*2)%c.width,(n*71+frames)%c.height,40+n%12,0,Math.PI*2);x.fill()}}
 x.fillStyle='white';x.font='bold 64px Tahoma';x.textAlign='center';x.fillText(prompt.slice(0,42),c.width/2,c.height/2);
 frames++;requestAnimationFrame(draw)
}}
draw();
document.querySelector('#record').onclick=()=>{{const stream=c.captureStream(30),rec=new MediaRecorder(stream,{{mimeType:'video/webm'}}),chunks=[];
 rec.ondataavailable=e=>chunks.push(e.data);rec.onstop=()=>{{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(chunks,{{type:'video/webm'}}));a.download='video.webm';a.click()}};
 rec.start();setTimeout(()=>rec.stop(),8000);document.querySelector('#record').textContent='جارٍ التصوير...'}}
</script></body></html>"""
    target = project / "video.html"
    target.write_text(html, encoding="utf-8")
    return jsonify(ok=True, project=project.name, url=f"/preview/{project.name}/video.html")


@app.post("/api/channels/send")
@require_owner
@require_api_key
def api_channel_send():
    payload = request.get_json(force=True, silent=True) or {}
    chat_id = str(payload.get("chat_id") or "").strip()
    text = str(payload.get("text") or "").strip()
    if not chat_id or not text:
        return jsonify(ok=False, error="رقم القناة والنص مطلوبان"), 400
    try:
        ai = ensure_ai()
        if not os.getenv("BOT_TOKEN"):
            return jsonify(ok=False, error="BOT_TOKEN غير مضبوط"), 503
        bot = ai.initialize()
        loop = asyncio.new_event_loop()
        sent = loop.run_until_complete(bot.send_message(chat_id, text))
        loop.close()
        return jsonify(ok=True, message_id=getattr(sent, "message_id", None))
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر إرسال الرسالة: {type(exc).__name__}: {exc}"), 502


@app.get("/api/social/status")
@require_owner
def api_social_status():
    return jsonify(ok=True, platforms={
        "telegram": bool(os.environ.get("BOT_TOKEN") and os.environ.get("TELEGRAM_CHANNEL_ID")),
        "discord": bool(os.environ.get("DISCORD_WEBHOOK_URL")),
        "slack": bool(os.environ.get("SLACK_WEBHOOK_URL")),
        "x": bool(os.environ.get("X_USER_ACCESS_TOKEN")),
        "facebook": bool(os.environ.get("FACEBOOK_PAGE_ID") and os.environ.get("FACEBOOK_PAGE_ACCESS_TOKEN")),
        "instagram": bool(os.environ.get("INSTAGRAM_BUSINESS_USER_ID") and os.environ.get("INSTAGRAM_ACCESS_TOKEN")),
    })


@app.post("/api/social/draft")
@require_owner
@require_api_key
def api_social_draft():
    payload = request.get_json(force=True, silent=True) or {}
    idea = str(payload.get("idea") or "").strip()
    targets = payload.get("targets")
    if not idea:
        return jsonify(ok=False, error="اكتب فكرة المنشور أولًا"), 400
    labels = {
        "telegram": "تيليجرام",
        "discord": "ديسكورد",
        "slack": "سلاك",
        "x": "منصة إكس",
        "facebook": "فيسبوك",
        "instagram": "إنستغرام",
    }
    platforms = [labels.get(str(target), str(target)) for target in targets or []]
    instruction = (
        "اكتب منشورًا جذابًا باللغة العربية الفصحى المبسطة، مناسبًا للنشر على "
        + (" و".join(platforms) if platforms else "منصات التواصل الاجتماعي")
        + ". اجعله واضحًا وطبيعيًا، أضف وسومًا قليلة مناسبة، ولا تدّع حقائق غير مذكورة. "
        "أعد نص المنشور فقط دون مقدمات أو تنسيق JSON. فكرة المستخدم: "
        + idea[:4000]
    )
    try:
        ai = ensure_ai()
        loop = _holder["loop"]
        if loop is not None and loop.is_running():
            result = asyncio.run_coroutine_threadsafe(
                ai.manager.chat([{"role": "user", "content": instruction}]), loop
            ).result(timeout=180)
        else:
            result = asyncio.run(ai.manager.chat([{"role": "user", "content": instruction}]))
        return jsonify(ok=True, draft=result.text, provider=result.provider, model=result.model)
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر إنشاء المنشور: {type(exc).__name__}: {exc}"), 502


@app.post("/api/social/publish")
@require_owner
@require_api_key
def api_social_publish():
    payload = request.get_json(force=True, silent=True) or {}
    text = str(payload.get("text") or "").strip()
    media_url = str(payload.get("media_url") or "").strip()
    targets = payload.get("targets")
    if not text:
        return jsonify(ok=False, error="اكتب المحتوى الذي تريد نشره"), 400
    if media_url and not is_public_media_url(media_url):
        return jsonify(ok=False, error="رابط الوسائط يجب أن يكون HTTPS عامًا وآمنًا"), 400
    if not isinstance(targets, list) or not targets:
        targets = ["telegram"]
    targets = list(dict.fromkeys(str(target).strip().lower() for target in targets if str(target).strip()))
    allowed_targets = {"telegram", "discord", "slack", "x", "facebook", "instagram"}
    if any(target not in allowed_targets for target in targets):
        return jsonify(ok=False, error="منصة نشر غير مدعومة"), 400
    results = publish_to_targets(text, media_url, targets)
    success = [name for name, result in results.items() if result.get("ok") is not False]
    return jsonify(ok=bool(success), published=success, results=results)


@app.post("/api/social/schedule")
@require_owner
@require_api_key
def api_social_schedule():
    payload = request.get_json(force=True, silent=True) or {}
    text = str(payload.get("text") or "").strip()
    media_url = str(payload.get("media_url") or "").strip()
    targets = payload.get("targets")
    scheduled_at = str(payload.get("scheduled_at") or "").strip()
    if not text or not scheduled_at:
        return jsonify(ok=False, error="النص ووقت النشر مطلوبان"), 400
    if media_url and not is_public_media_url(media_url):
        return jsonify(ok=False, error="رابط الوسائط يجب أن يكون HTTPS عامًا وآمنًا"), 400
    if not isinstance(targets, list) or not targets:
        targets = ["telegram"]
    targets = list(dict.fromkeys(str(target).strip().lower() for target in targets if str(target).strip()))
    allowed_targets = {"telegram", "discord", "slack", "x", "facebook", "instagram"}
    if any(target not in allowed_targets for target in targets):
        return jsonify(ok=False, error="منصة نشر غير مدعومة"), 400
    try:
        parsed = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        normalized = parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        return jsonify(ok=False, error="صيغة وقت النشر غير صحيحة"), 400
    conn = publish_db()
    cursor = conn.execute(
        "INSERT INTO scheduled_posts(targets,text,media_url,scheduled_at,status) VALUES(?,?,?,?,?)",
        (json.dumps(targets, ensure_ascii=False), text, media_url, normalized, "pending"),
    )
    conn.commit()
    post_id = cursor.lastrowid
    conn.close()
    ensure_scheduler()
    return jsonify(ok=True, id=post_id, scheduled_at=normalized)


@app.get("/api/social/history")
@require_owner
def api_social_history():
    ensure_scheduler()
    conn = publish_db()
    rows = conn.execute(
        "SELECT id,targets,text,media_url,scheduled_at,status,result "
        "FROM scheduled_posts ORDER BY id DESC LIMIT 100"
    ).fetchall()
    conn.close()
    return jsonify(ok=True, posts=[dict(row) for row in rows])


@app.get("/api/github/status")
@require_api_key
def api_github_status():
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    try:
        result = subprocess.run(
            ["git", "-C", str(BASE), "status", "--short", "--branch"],
            capture_output=True, text=True, timeout=20
        )
        remote = subprocess.run(
            ["git", "-C", str(BASE), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=20
        )
        remote_url = remote.stdout.strip()
        parsed_remote = urllib.parse.urlsplit(remote_url)
        if parsed_remote.password or parsed_remote.username:
            host = parsed_remote.hostname or ""
            if parsed_remote.port:
                host += f":{parsed_remote.port}"
            remote_url = urllib.parse.urlunsplit(
                (parsed_remote.scheme, host, parsed_remote.path, "", "")
            )
        return jsonify(ok=True, connected=bool(token), status=result.stdout.strip(),
                       remote=remote_url)
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر قراءة حالة Git: {type(exc).__name__}: {exc}")


@app.get("/api/admin/source")
@require_owner
def api_admin_source():
    allowed = ("app.py", "ai_bot.py", "requirements.txt", "README.md")
    files = []
    for name in allowed:
        path = Path(BASE) / name
        if path.exists():
            files.append({
                "path": name,
                "size": path.stat().st_size,
                "content": path.read_text(encoding="utf-8", errors="replace"),
            })
    return jsonify(ok=True, files=files)


@app.post("/api/admin/source/save")
@require_owner
@require_api_key
def api_admin_source_save():
    payload = request.get_json(force=True, silent=True) or {}
    relative = str(payload.get("path") or "")
    content = payload.get("content")
    allowed = {"app.py", "ai_bot.py", "requirements.txt", "README.md"}
    if relative not in allowed:
        return jsonify(ok=False, error="ملف غير مسموح بتعديله"), 400
    if not isinstance(content, str):
        return jsonify(ok=False, error="المحتوى يجب أن يكون نصًا"), 400
    target = Path(BASE) / relative
    target.write_text(content, encoding="utf-8")

    message = str(payload.get("message") or "Update AI studio from owner console").strip()
    commit_enabled = bool(payload.get("commit", True))
    push_enabled = bool(payload.get("push", True))
    result = {"ok": True, "path": relative}
    try:
        if commit_enabled:
            added = subprocess.run(
                ["git", "-C", str(BASE), "add", "--", relative],
                capture_output=True, text=True, timeout=20,
            )
            if added.returncode != 0:
                return jsonify(ok=False, error="تعذر تجهيز الملف للحفظ", details=added.stderr[-1000:])
            committed = subprocess.run(
                ["git", "-C", str(BASE), "-c", "user.name=Abdo Mahmoud",
                 "-c", "user.email=" + OWNER_EMAIL, "commit", "-m", message,
                 "--", relative],
                capture_output=True, text=True, timeout=30,
            )
            if committed.returncode != 0:
                return jsonify(ok=False, error="تعذر إنشاء الحفظ في Git",
                               details=(committed.stderr or committed.stdout)[-1000:])
            result["commit"] = committed.stdout.strip()
        if push_enabled:
            pushed = subprocess.run(["git", "-C", str(BASE), "push", "origin", "main"],
                                    capture_output=True, text=True, timeout=60, env=git_environment())
            if pushed.returncode != 0:
                return jsonify(ok=False, error="تم حفظ الملف لكن تعذر الدفع إلى GitHub",
                               details=pushed.stderr[-1000:])
    except Exception as exc:
        return jsonify(ok=False, error=f"تم حفظ الملف لكن تعذر الحفظ في Git: {type(exc).__name__}: {exc}")
    return jsonify(result)


@app.post("/api/admin/update")
@require_owner
@require_api_key
def api_admin_update():
    try:
        fetch = subprocess.run(["git", "-C", str(BASE), "fetch", "origin", "main"],
                               capture_output=True, text=True, timeout=60, env=git_environment())
        if fetch.returncode != 0:
            return jsonify(ok=False, error="تعذر جلب التحديث", details=fetch.stderr[-1000:])
        pull = subprocess.run(["git", "-C", str(BASE), "pull", "--ff-only", "origin", "main"],
                              capture_output=True, text=True, timeout=60, env=git_environment())
        if pull.returncode != 0:
            return jsonify(ok=False, error="تعذر تطبيق التحديث", details=pull.stderr[-1000:])
        deps = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
             "-q", "-r", os.path.join(BASE, "requirements.txt")],
            capture_output=True, text=True, timeout=300,
        )
        if deps.returncode != 0:
            return jsonify(ok=False, error="الكود جُلب لكن تعذر تحديث المكتبات",
                           details=deps.stderr[-1000:])
        reload_requested = False
        try:
            parent_pid = os.getppid()
            with open("/proc/self/cmdline", "rb") as cmdline:
                if b"gunicorn" in cmdline.read():
                    os.kill(parent_pid, signal.SIGHUP)
                    reload_requested = True
        except Exception:
            reload_requested = False
        return jsonify(ok=True, output=pull.stdout.strip(),
                       reloading=reload_requested)
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر تحديث التطبيق: {type(exc).__name__}: {exc}")


@app.get("/")
def index():
    return redirect("/studio")


@app.get("/studio")
def studio():
    return """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>استوديو كلّ شيء</title>
<style>
:root{color-scheme:dark;--bg:#090b10;--panel:#11151d;--line:#252b38;--text:#f2f5f9;--muted:#9da8b8;--accent:#7568f6}
*{box-sizing:border-box}body{margin:0;height:100vh;overflow:hidden;background:var(--bg);color:var(--text);font-family:Tahoma,Arial,sans-serif}
.app{display:grid;grid-template-columns:232px 1fr;height:100vh}.side{background:#0d1017;border-left:1px solid var(--line);padding:16px;display:flex;flex-direction:column;gap:8px}
.brand{display:flex;gap:10px;align-items:center;font-weight:bold;padding:4px 4px 16px}.logo{width:38px;height:38px;border-radius:11px;display:grid;place-items:center;background:linear-gradient(135deg,#7568f6,#38bdf8)}
.nav button,.primary{width:100%;border:1px solid transparent;background:transparent;color:var(--muted);padding:11px 12px;border-radius:9px;text-align:right;cursor:pointer}
.nav button.active,.nav button:hover{background:#171b25;border-color:var(--line);color:white}.primary{background:var(--accent);color:white;text-align:center;border:0}.primary:disabled{opacity:.5}
.main{min-width:0;display:grid;grid-template-rows:58px 1fr}.top{border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;padding:0 20px}.online{color:#86efac;font-size:13px}
.view{display:none;min-height:0}.view.active{display:grid}.chatView{grid-template-rows:1fr auto}.chat{overflow:auto;padding:24px}.bubble{max-width:760px;border:1px solid var(--line);background:var(--panel);border-radius:14px;padding:13px 15px;margin:10px 0;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.7}.bubble.user{margin-right:auto;background:#554bd1}.bubble pre{direction:ltr;text-align:left;background:#080a0f;padding:12px;border-radius:8px;overflow:auto}
.composer{display:flex;gap:8px;padding:12px 18px;border-top:1px solid var(--line)}textarea,input,select{background:#151922;border:1px solid var(--line);border-radius:9px;color:white;padding:10px}textarea{flex:1;resize:none;height:46px}.send{width:46px;border:0;border-radius:9px;background:var(--accent);color:white}
.projectView{grid-template-columns:260px 1fr}.projectSide{border-left:1px solid var(--line);padding:14px;overflow:auto}.workspace{display:grid;grid-template-columns:220px 1fr 1fr;min-height:0}.files{border-left:1px solid var(--line);padding:10px;overflow:auto}.editor{border-left:1px solid var(--line);display:flex;flex-direction:column}.editor textarea{border:0;border-radius:0;resize:none;flex:1;font-family:monospace;direction:ltr}.preview{min-height:0}.preview iframe{border:0;width:100%;height:100%;background:white}
.cardGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;padding:20px;overflow:auto}.card{border:1px solid var(--line);background:var(--panel);border-radius:13px;padding:16px}.card h3{margin-top:0}.card input,.card textarea,.card select{width:100%;margin:7px 0}.card textarea{height:100px}.resultImage{width:100%;border-radius:10px;margin-top:10px}.mono{direction:ltr;text-align:left;white-space:pre-wrap;background:#080a0f;border-radius:8px;padding:10px}.ownerEditor{grid-column:1/-1}.ownerEditor textarea{height:360px;direction:ltr;text-align:left;font-family:monospace}
.channelTools{padding:20px;overflow:auto}.channelTools input,.channelTools textarea{width:100%;margin:8px 0}.channelTools textarea{height:130px}
.projectItem{border:1px solid var(--line);border-radius:8px;padding:9px;margin:6px 0;cursor:pointer}.projectItem:hover{border-color:var(--accent)}
.fileItem{direction:ltr;text-align:left;padding:8px;border-radius:7px;cursor:pointer}.fileItem:hover{background:#1a1f29}
@media(max-width:900px){.app{grid-template-columns:56px 1fr}.brand span,.nav button span{display:none}.nav button{text-align:center}.projectView{grid-template-columns:1fr}.projectSide{display:none}.workspace{grid-template-columns:1fr}.files{display:none}.preview{display:none}}
</style>
</head>
<body>
<div class="app">
<aside class="side">
<div class="brand"><div class="logo">ذكا</div><span>استوديو كل شيء</span></div>
<nav class="nav">
<button class="active" data-view="chat"><span>💬 الدردشة الذكية</span></button>
<button data-view="projects"><span>🧩 التطبيقات والمشاريع</span></button>
<button data-view="media"><span>🖼️ الصور والفيديو</span></button>
<button data-view="channels"><span>📣 إدارة القنوات والبوتات</span></button>
<button data-view="social"><span>🌐 النشر الاجتماعي</span></button>
<button data-view="github"><span>🐙 GitHub</span></button>
</nav>
</aside>
<main class="main">
<header class="top"><strong id="title">الدردشة الذكية</strong><div><span class="online" id="status">● متصل</span> <select id="provider"><option value="">أفضل مزود متاح</option></select></div></header>
<section id="chat" class="view chatView active"><div id="chatBox" class="chat"><div class="bubble">مرحبًا بك. أستطيع المساعدة في البرمجة، إنشاء تطبيقات كاملة، ومعاينة المشاريع مباشرة.</div></div><div class="composer"><textarea id="prompt" placeholder="صف ما تريد إنشاءه أو تعديله..."></textarea><button class="send" id="send">↑</button></div></section>
<section id="projects" class="view projectView">
<div class="projectSide"><button class="primary" id="newProject">+ مشروع جديد</button><button class="primary" id="generateProject" style="margin-top:8px">✨ إنشاء تطبيق بالذكاء</button><div id="projectList"></div></div>
<div class="workspace"><div class="files" id="fileList"></div><div class="editor"><textarea id="codeEditor" spellcheck="false" placeholder="اختر ملفًا للتعديل"></textarea><button class="primary" id="saveFile">حفظ الملف</button></div><div class="preview"><iframe id="preview" title="معاينة التطبيق"></iframe></div></div>
</section>
<section id="media" class="view"><div class="cardGrid">
<div class="card"><h3>توليد صورة</h3><textarea id="imagePrompt" placeholder="صف الصورة بالتفصيل"></textarea><button class="primary" id="makeImage">إنشاء الصورة</button><img class="resultImage" id="imageResult" alt="الصورة الناتجة"></div>
<div class="card"><h3>توليد مشروع فيديو متحرك</h3><textarea id="videoPrompt" placeholder="صف مشهد الفيديو والنصوص والحركة"></textarea><button class="primary" id="makeVideo">إنشاء معاينة فيديو</button><div id="videoResult"></div></div>
</div></section>
<section id="channels" class="view"><div class="channelTools"><div class="card"><h3>إرسال عبر بوت تيليجرام</h3><input id="chatId" placeholder="معرّف القناة أو المحادثة"><textarea id="channelText" placeholder="النص الذي تريد إرساله"></textarea><button class="primary" id="sendChannel">إرسال</button><div id="channelResult"></div></div></div></section>
<section id="social" class="view"><div class="channelTools">
<div class="card"><h3>النشر الموحد على المنصات</h3>
<div id="socialStatus">جارٍ قراءة إعدادات النشر...</div>
<div style="display:grid;grid-template-columns:repeat(3,minmax(140px,1fr));gap:8px">
<label><input type="checkbox" class="socialTarget" value="telegram" checked> تيليجرام</label>
<label><input type="checkbox" class="socialTarget" value="discord"> ديسكورذ</label>
<label><input type="checkbox" class="socialTarget" value="slack"> سلاك</label>
<label><input type="checkbox" class="socialTarget" value="x"> X</label>
<label><input type="checkbox" class="socialTarget" value="facebook"> فيسبوك</label>
<label><input type="checkbox" class="socialTarget" value="instagram"> إنستغرام</label>
</div>
<textarea id="socialText" placeholder="اكتب المحتوى الذكي للنشر"></textarea>
<input id="socialMedia" placeholder="رابط صورة أو فيديو عام (اختياري)">
<input id="socialSchedule" type="datetime-local" aria-label="وقت الجدولة">
<button class="primary" id="draftPost">✨ اكتب المحتوى بالذكاء الاصطناعي</button>
<button class="primary" id="publishNow">نشر الآن</button>
<button class="primary" id="schedulePost" style="margin-top:8px">جدولة المنشور</button>
<button class="primary" id="loadHistory" style="margin-top:8px">عرض المنشورات المجدولة</button>
<pre class="mono" id="socialResult"></pre></div></div></section>
<section id="github" class="view"><div class="cardGrid">
<div class="card"><h3>حالة مستودع GitHub</h3><button class="primary" id="githubStatus">تحديث الحالة</button><pre class="mono" id="githubResult">اضغط لتحديث الحالة.</pre></div>
<div class="card"><h3>ملكية التطبيق وتحديثه</h3><div id="ownerStatus">جارٍ التحقق...</div><button class="primary" id="ownerLogin">تسجيل الدخول كمالك التطبيق</button><button class="primary" id="ownerLogout" style="margin-top:8px">تسجيل الخروج</button><button class="primary" id="appUpdate" style="margin-top:8px">تحديث التطبيق من GitHub الآن</button><pre class="mono" id="ownerResult"></pre></div>
<div class="card ownerEditor" id="sourcePanel" style="display:none"><h3>تعديل ملفات التطبيق</h3><select id="sourceFile"><option value="">اختر ملفًا</option></select><textarea id="sourceEditor" spellcheck="false" placeholder="محتوى الملف المحدد"></textarea><input id="sourceMessage" value="تحديث التطبيق من لوحة المالك" aria-label="رسالة التحديث"><button class="primary" id="saveSource">حفظ التعديل ودفعه للمستخدمين</button><pre class="mono" id="sourceResult"></pre></div>
</div></section>
</main></div>
<script>
const key=()=>localStorage.aiKey||'';let messages=[],project=null,currentFile=null,csrfToken='';
function esc(s){const d=document.createElement('div');d.textContent=s;return d.innerHTML}
function fmt(s){return esc(s).replace(/```([^\\n]*)\\n([\\s\\S]*?)```/g,(m,l,c)=>'<pre><code>'+c+'</code></pre>').replace(/\\n/g,'<br>')}
function auth(extra={}){return Object.assign({'Content-Type':'application/json','X-API-Key':key(),'X-CSRF-Token':csrfToken},extra)}
async function req(url,opt={}){const r=await fetch(url,opt);const d=await r.json();if(!r.ok&&!d.ok)throw new Error(d.error||'تعذر تنفيذ الطلب');return d}
function pretty(d){return JSON.stringify(d,null,2).replaceAll('"telegram"','"تيليجرام"').replaceAll('"discord"','"ديسكورد"').replaceAll('"slack"','"سلاك"').replaceAll('"facebook"','"فيسبوك"').replaceAll('"instagram"','"إنستغرام"').replaceAll('"published"','"تم النشر"').replaceAll('"failed"','"فشل"').replaceAll('"partial"','"نُشر جزئيًا"').replaceAll('"pending"','"بانتظار النشر"')}
document.querySelectorAll('.nav button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('.nav button').forEach(x=>x.classList.remove('active'));b.classList.add('active');
 document.querySelectorAll('.view').forEach(v=>v.classList.remove('active'));document.querySelector('#'+b.dataset.view).classList.add('active');
 document.querySelector('#title').textContent=b.textContent.trim();
 if(b.dataset.view==='projects')loadProjects();
});
async function providers(){try{const d=await req('/api/providers',{headers:{'X-API-Key':key()}});document.querySelector('#status').textContent=d.ok?'● متصل':'● غير متصل';const p=document.querySelector('#provider');(d.providers||[]).filter(x=>x.ready).forEach(x=>p.add(new Option(x.label+' · '+x.model,x.name)))}catch(e){document.querySelector('#status').textContent='● غير متصل'}}
function addChat(role,text){const d=document.createElement('div');d.className='bubble '+(role==='user'?'user':'');d.innerHTML=role==='user'?esc(text):fmt(text);document.querySelector('#chatBox').appendChild(d);d.scrollIntoView()}
async function chat(){const t=document.querySelector('#prompt').value.trim();if(!t)return;document.querySelector('#prompt').value='';addChat('user',t);messages.push({role:'user',content:t});const d=document.createElement('div');d.className='bubble';d.textContent='يفكر الآن...';document.querySelector('#chatBox').appendChild(d);try{const r=await req('/api/chat',{method:'POST',headers:auth(),body:JSON.stringify({messages,provider:document.querySelector('#provider').value||null})});d.innerHTML=fmt(r.text);messages.push({role:'assistant',content:r.text})}catch(e){d.textContent='خطأ: '+e.message}}
document.querySelector('#send').onclick=chat;document.querySelector('#prompt').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();chat()}};
async function loadProjects(){const d=await req('/api/projects',{headers:{'X-API-Key':key()}});const out=document.querySelector('#projectList');out.innerHTML='';d.projects.forEach(p=>{const x=document.createElement('div');x.className='projectItem';x.textContent=p.name+' · '+p.files+' ملف';out.appendChild(x);x.onclick=()=>openProject(p.id)})}
document.querySelector('#newProject').onclick=async()=>{const name=prompt('اسم المشروع');if(!name)return;const d=await req('/api/projects',{method:'POST',headers:auth(),body:JSON.stringify({name,files:{'index.html':'<!doctype html><html lang=\"ar\" dir=\"rtl\"><head><meta charset=\"utf-8\"><title>'+name+'</title></head><body><h1>'+name+'</h1></body></html>'}})});await loadProjects();openProject(d.project.id)};
document.querySelector('#generateProject').onclick=async()=>{const name=prompt('اسم التطبيق');if(!name)return;const promptText=prompt('صف التطبيق بالتفصيل');if(!promptText)return;const d=await req('/api/projects',{method:'POST',headers:auth(),body:JSON.stringify({name})});try{const g=await req('/api/projects/'+encodeURIComponent(d.project.id)+'/generate',{method:'POST',headers:auth(),body:JSON.stringify({prompt:promptText})});await loadProjects();await openProject(d.project.id);alert('تم إنشاء التطبيق ومعاينته')}catch(e){alert(e.message)}};
async function openProject(id){project=id;const d=await req('/api/projects/'+encodeURIComponent(id)+'/files',{headers:{'X-API-Key':key()}});const list=document.querySelector('#fileList');list.innerHTML='';d.files.forEach(f=>{const x=document.createElement('div');x.className='fileItem';x.textContent=f.path;list.appendChild(x);x.onclick=()=>{currentFile=f.path;document.querySelector('#codeEditor').value=f.content}});document.querySelector('#preview').src='/preview/'+encodeURIComponent(id)+'/'}
document.querySelector('#saveFile').onclick=async()=>{if(!project||!currentFile)return alert('اختر ملفًا أولًا');await req('/api/projects/'+encodeURIComponent(project)+'/files',{method:'POST',headers:auth(),body:JSON.stringify({path:currentFile,content:document.querySelector('#codeEditor').value})});document.querySelector('#preview').src='/preview/'+encodeURIComponent(project)+'/'+currentFile+'?v='+Date.now()};
document.querySelector('#makeImage').onclick=async()=>{const prompt=document.querySelector('#imagePrompt').value.trim();if(!prompt)return;try{const d=await req('/api/image',{method:'POST',headers:auth(),body:JSON.stringify({prompt})});document.querySelector('#imageResult').src=d.url}catch(e){alert(e.message)}};
document.querySelector('#makeVideo').onclick=async()=>{const prompt=document.querySelector('#videoPrompt').value.trim();if(!prompt)return;try{const d=await req('/api/video',{method:'POST',headers:auth(),body:JSON.stringify({prompt,project:'فيديو-'+Date.now()})});document.querySelector('#videoResult').innerHTML='<iframe style=\"width:100%;height:320px;border:1px solid #252b38\" src=\"'+d.url+'\"></iframe>'}catch(e){alert(e.message)}};
document.querySelector('#sendChannel').onclick=async()=>{try{const d=await req('/api/channels/send',{method:'POST',headers:auth(),body:JSON.stringify({chat_id:document.querySelector('#chatId').value,text:document.querySelector('#channelText').value})});document.querySelector('#channelResult').textContent='تم الإرسال: '+d.message_id}catch(e){document.querySelector('#channelResult').textContent='خطأ: '+e.message}};
function socialTargets(){return [...document.querySelectorAll('.socialTarget:checked')].map(x=>x.value)}
async function socialStatus(){try{const d=await req('/api/social/status',{headers:{'X-CSRF-Token':csrfToken}});const names={telegram:'تيليجرام',discord:'ديسكورد',slack:'سلاك',x:'إكس',facebook:'فيسبوك',instagram:'إنستغرام'};document.querySelector('#socialStatus').textContent='المنصات المضبوطة: '+Object.entries(d.platforms).filter(x=>x[1]).map(x=>names[x[0]]||x[0]).join('، ')}catch(e){document.querySelector('#socialStatus').textContent='سجّل الدخول كمالك أولًا'}}
document.querySelector('#draftPost').onclick=async()=>{try{const d=await req('/api/social/draft',{method:'POST',headers:auth(),body:JSON.stringify({idea:document.querySelector('#socialText').value,targets:socialTargets()})});document.querySelector('#socialText').value=d.draft;document.querySelector('#socialResult').textContent='تم تجهيز مسودة بالعربية. راجعها قبل النشر.'}catch(e){document.querySelector('#socialResult').textContent='خطأ: '+e.message}};
document.querySelector('#publishNow').onclick=async()=>{try{const d=await req('/api/social/publish',{method:'POST',headers:auth(),body:JSON.stringify({text:document.querySelector('#socialText').value,media_url:document.querySelector('#socialMedia').value,targets:socialTargets()})});document.querySelector('#socialResult').textContent=pretty(d)}catch(e){document.querySelector('#socialResult').textContent='خطأ: '+e.message}};
document.querySelector('#schedulePost').onclick=async()=>{try{const d=await req('/api/social/schedule',{method:'POST',headers:auth(),body:JSON.stringify({text:document.querySelector('#socialText').value,media_url:document.querySelector('#socialMedia').value,targets:socialTargets(),scheduled_at:new Date(document.querySelector('#socialSchedule').value).toISOString()})});document.querySelector('#socialResult').textContent=pretty(d)}catch(e){document.querySelector('#socialResult').textContent='خطأ: '+e.message}};
document.querySelector('#loadHistory').onclick=async()=>{try{const d=await req('/api/social/history',{headers:{'X-CSRF-Token':csrfToken}});document.querySelector('#socialResult').textContent=pretty(d.posts)}catch(e){document.querySelector('#socialResult').textContent='خطأ: '+e.message}};
document.querySelector('#githubStatus').onclick=async()=>{try{const d=await req('/api/github/status',{headers:{'X-API-Key':key()}});document.querySelector('#githubResult').textContent=JSON.stringify(d,null,2)}catch(e){document.querySelector('#githubResult').textContent=e.message}};
async function loadSource(){try{const d=await req('/api/admin/source',{headers:{'X-CSRF-Token':csrfToken}});const select=document.querySelector('#sourceFile');select.innerHTML='<option value="">اختر ملفًا</option>';d.files.forEach(f=>{const o=new Option(f.path,f.path);select.add(o)});window.sourceFiles=d.files;document.querySelector('#sourcePanel').style.display='block'}catch(e){document.querySelector('#ownerResult').textContent=e.message}}
document.querySelector('#sourceFile').onchange=()=>{const f=(window.sourceFiles||[]).find(x=>x.path===document.querySelector('#sourceFile').value);document.querySelector('#sourceEditor').value=f?f.content:''};
document.querySelector('#saveSource').onclick=async()=>{try{const d=await req('/api/admin/source/save',{method:'POST',headers:auth(),body:JSON.stringify({path:document.querySelector('#sourceFile').value,content:document.querySelector('#sourceEditor').value,message:document.querySelector('#sourceMessage').value,commit:true,push:true})});document.querySelector('#sourceResult').textContent=JSON.stringify(d,null,2)}catch(e){document.querySelector('#sourceResult').textContent='خطأ: '+e.message}};
async function ownerStatus(){try{const d=await req('/api/auth/status');csrfToken=d.csrf_token||'';document.querySelector('#ownerStatus').textContent=d.owner?'مالك التطبيق: '+(d.login||d.email):'غير مسجل كمالك — البريد المصرح به: '+d.owner_email+(d.oauth_configured?'':' — يلزم إعداد تسجيل دخول GitHub على الخادم');document.querySelector('#ownerLogin').style.display=d.owner?'none':'block';document.querySelector('#ownerLogin').disabled=!d.oauth_configured;document.querySelector('#ownerLogout').style.display=d.owner?'block':'none';document.querySelector('#appUpdate').style.display=d.owner?'block':'none';if(d.owner){loadSource();socialStatus()}}catch(e){document.querySelector('#ownerStatus').textContent=e.message}}
document.querySelector('#ownerLogin').onclick=()=>location.href='/api/auth/github';
document.querySelector('#ownerLogout').onclick=async()=>{await req('/api/auth/logout',{method:'POST'});ownerStatus()};
document.querySelector('#appUpdate').onclick=async()=>{try{const d=await req('/api/admin/update',{method:'POST',headers:auth()});document.querySelector('#ownerResult').textContent=JSON.stringify(d,null,2)}catch(e){document.querySelector('#ownerResult').textContent='خطأ: '+e.message}};
ownerStatus();
providers();
</script>
</body></html>""", 200, {"Content-Type":"text/html; charset=utf-8"}


@app.get("/legacy")
def legacy_index():
    return """<!doctype html>
<html lang="ar" dir="rtl">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>استوديو الذكاء البرمجي</title>
  <style>
    :root { color-scheme: dark; --bg:#090b10; --panel:#11151d; --line:#252b38; --text:#edf2f7; --muted:#9ca7b8; --accent:#7c6df2; --accent2:#38bdf8; }
    * { box-sizing:border-box }
    body { margin:0; background:radial-gradient(circle at 20% 0%,#171a35 0,transparent 32%),var(--bg); color:var(--text); font-family:Inter,Tahoma,Arial,sans-serif; height:100vh; overflow:hidden }
    .app { display:grid; grid-template-columns:260px 1fr; height:100vh }
    aside { border-left:1px solid var(--line); background:rgba(13,16,24,.92); padding:18px; display:flex; flex-direction:column; gap:14px }
    main { min-width:0; display:grid; grid-template-rows:62px 1fr auto; }
    .brand { display:flex; align-items:center; gap:10px; font-weight:800 }
    .logo { width:38px;height:38px;border-radius:12px;background:linear-gradient(135deg,var(--accent),var(--accent2));display:grid;place-items:center }
    .new { border:1px solid var(--line);background:#171c27;color:white;border-radius:12px;padding:12px;cursor:pointer }
    .history { flex:1;overflow:auto }.item{padding:10px;border-radius:9px;color:var(--muted);font-size:14px}
    header { border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;padding:0 22px;background:rgba(9,11,16,.72);backdrop-filter:blur(12px)}
    select,button,input { font:inherit }
    select { border:1px solid var(--line);border-radius:9px;background:#151922;color:white;padding:8px 10px;max-width:200px }
    .status { color:#86efac;font-size:13px }
    #chat { overflow:auto;padding:28px max(28px,calc((100% - 860px)/2));scroll-behavior:smooth }
    .message { display:flex;gap:12px;margin:0 0 22px;line-height:1.75 }.message.user{justify-content:flex-end}
    .bubble { max-width:min(760px,88%);border:1px solid var(--line);border-radius:16px;padding:14px 16px;background:var(--panel);white-space:pre-wrap;overflow-wrap:anywhere }
    .user .bubble { background:linear-gradient(135deg,#6358d7,#4f46b8);border-color:#7168db }
    .role { width:32px;height:32px;border-radius:10px;display:grid;place-items:center;flex:none;background:#202634;font-size:13px }
    pre { direction:ltr;text-align:left;white-space:pre-wrap;border-radius:12px;background:#080a0f;border:1px solid var(--line);padding:14px;overflow:auto }
    code { font-family:"SFMono-Regular",Consolas,monospace }
    .composer { padding:14px 22px 20px }
    .box { max-width:860px;margin:auto;border:1px solid var(--line);border-radius:17px;background:#121620;display:flex;align-items:flex-end;padding:8px;box-shadow:0 12px 40px rgba(0,0,0,.25) }
    textarea { flex:1;resize:none;border:0;outline:0;background:transparent;color:white;padding:10px;min-height:48px;max-height:180px }
    .send { width:42px;height:42px;border:0;border-radius:11px;background:var(--accent);color:white;cursor:pointer;font-size:18px }
    .send:disabled { opacity:.55;cursor:wait }
    .hint { text-align:center;color:var(--muted);font-size:12px;margin-top:8px }
    @media(max-width:760px){.app{grid-template-columns:1fr}aside{display:none}header{padding:0 14px}.composer{padding:10px}.bubble{max-width:92%}}
  </style>
</head>
<body>
<div class="app">
  <aside>
    <div class="brand"><div class="logo">ذكا</div><span>استوديو الذكاء البرمجي</span></div>
    <button class="new" id="newChat">+ محادثة جديدة</button>
    <div class="history"><div class="item">محادثة البرمجة الحالية</div></div>
  </aside>
  <main>
    <header>
      <strong>المساعد البرمجي الذكي</strong>
      <div style="display:flex;align-items:center;gap:10px">
        <span class="status" id="status">● متصل</span>
        <select id="provider"><option value="">أسرع مزود متاح</option></select>
      </div>
    </header>
    <div id="chat">
      <div class="message">      <div class="role">ذكا</div><div class="bubble">مرحبًا. أقدر أنشئ وأشرح الكود، أصلح الأخطاء، وأنظم مشروعك. اكتب المهمة المطلوبة.</div></div>
    </div>
    <div class="composer">
      <div class="box">
        <textarea id="prompt" rows="1" placeholder="صف التطبيق أو المشكلة البرمجية..."></textarea>
        <button class="send" id="send" title="إرسال">↑</button>
      </div>
      <div class="hint">يدعم HTML وCSS وJavaScript وPython وواجهة GitHub البرمجية</div>
    </div>
  </main>
</div>
<script>
const chat=document.querySelector('#chat'), prompt=document.querySelector('#prompt'), send=document.querySelector('#send'), provider=document.querySelector('#provider');
let messages=[];
function escapeHtml(s){const e=document.createElement('div');e.textContent=s;return e.innerHTML}
function formatText(s){return escapeHtml(s).replace(/```([^\\n]*)\\n([\\s\\S]*?)```/g,(m,lang,code)=>'<pre><code>'+code.trim().replace(/&lt;\\/?(?:pre|code)&gt;/g,'')+'</code></pre>').replace(/\\n/g,'<br>')}
function add(role,text){
  const div=document.createElement('div'); div.className='message '+(role==='user'?'user':'');
  div.innerHTML=(role==='user'?'<div class="bubble"></div>':'<div class="role">ذكا</div><div class="bubble"></div>');
  div.querySelector('.bubble').innerHTML=role==='user'?escapeHtml(text):formatText(text);
  chat.appendChild(div); chat.scrollTop=chat.scrollHeight; return div.querySelector('.bubble');
}
async function loadProviders(){
  try{
    const r=await fetch('/api/providers',{headers:{'X-API-Key':localStorage.aiKey||''}});
    const d=await r.json();
    document.querySelector('#status').textContent=d.ok?'● متصل':'● غير متصل';
    if(d.ok)(d.providers||[]).filter(p=>p.ready).forEach(p=>provider.add(new Option(p.label+' · '+p.model,p.name)));
  }catch(e){document.querySelector('#status').textContent='● غير متصل'}
}
async function submit(){
  const text=prompt.value.trim(); if(!text||send.disabled)return;
  prompt.value='';prompt.style.height='48px';add('user',text);
  messages.push({role:'user',content:text});
  send.disabled=true;add('assistant','يفكر الآن…');
  const bubble=chat.lastElementChild.querySelector('.bubble');
  try{
    const r=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json','X-API-Key':localStorage.aiKey||''},body:JSON.stringify({messages,provider:provider.value||null})});
    const d=await r.json();
    if(!d.ok)throw new Error(d.error||'تعذر الحصول على إجابة');
    bubble.innerHTML=formatText(d.text); messages.push({role:'assistant',content:d.text});
  }catch(e){bubble.textContent='خطأ: '+e.message}
  finally{send.disabled=false;chat.scrollTop=chat.scrollHeight}
}
send.addEventListener('click',submit);
prompt.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();submit()}});
prompt.addEventListener('input',()=>{prompt.style.height='48px';prompt.style.height=Math.min(prompt.scrollHeight,180)+'px'});
document.querySelector('#newChat').addEventListener('click',()=>{messages=[];chat.innerHTML='<div class="message"><div class="role">AI</div><div class="bubble">ابدأ محادثة برمجية جديدة.</div></div>';prompt.focus()});
loadProviders();
</script>
</body>
</html>""", 200, {"Content-Type":"text/html; charset=utf-8"}


try:
    import site_pages
    site_pages.register(app)
    log("site pages registered")
except Exception as exc:  # noqa: BLE001
    log(f"site pages register failed: {type(exc).__name__}: {exc}")

try:
    appbuild.register(app)
    log("appbuild registered")
except Exception as exc:  # noqa: BLE001
    log(f"appbuild register failed: {type(exc).__name__}: {exc}")
