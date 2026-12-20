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
import json
import re
from pathlib import Path
from functools import wraps

from flask import Flask, abort, jsonify, request, send_file, redirect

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

API_KEY = os.environ.get("WEB_API_KEY", "").strip()
WORKSPACE = Path(os.environ.get("WORKSPACE_PATH", os.path.join(BASE, "workspace"))).resolve()
WORKSPACE.mkdir(parents=True, exist_ok=True)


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
        if API_KEY:
            supplied = request.headers.get("X-API-Key", "").strip()
            if supplied != API_KEY:
                abort(401)
        return view(*args, **kwargs)
    return protected


@app.post("/telegram/<secret>")
def hook(secret: str):
    ensure_booted()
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

    loop = _holder["loop"]
    try:
        future = asyncio.run_coroutine_threadsafe(
            ai.manager.chat(messages, provider=provider, model=model),
            loop,
        )
        result = future.result(timeout=180)
        return jsonify(
            ok=True,
            text=result.text,
            provider=result.provider,
            model=result.model,
            elapsed=result.elapsed,
        )
    except Exception as exc:
        return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 502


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
    url = provider.image(prompt, width=width, height=height, seed=seed)
    return jsonify(ok=True, url=url)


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
        return jsonify(ok=True, connected=bool(token), status=result.stdout.strip(),
                       remote=remote.stdout.strip())
    except Exception as exc:
        return jsonify(ok=False, error=f"تعذر قراءة حالة Git: {type(exc).__name__}: {exc}")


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
.cardGrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;padding:20px;overflow:auto}.card{border:1px solid var(--line);background:var(--panel);border-radius:13px;padding:16px}.card h3{margin-top:0}.card input,.card textarea,.card select{width:100%;margin:7px 0}.card textarea{height:100px}.resultImage{width:100%;border-radius:10px;margin-top:10px}.mono{direction:ltr;text-align:left;white-space:pre-wrap;background:#080a0f;border-radius:8px;padding:10px}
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
<section id="github" class="view"><div class="cardGrid"><div class="card"><h3>حالة مستودع GitHub</h3><button class="primary" id="githubStatus">تحديث الحالة</button><pre class="mono" id="githubResult">اضغط لتحديث الحالة.</pre></div></div></section>
</main></div>
<script>
const key=()=>localStorage.aiKey||'';let messages=[],project=null,currentFile=null;
function esc(s){const d=document.createElement('div');d.textContent=s;return d.innerHTML}
function fmt(s){return esc(s).replace(/```([^\\n]*)\\n([\\s\\S]*?)```/g,(m,l,c)=>'<pre><code>'+c+'</code></pre>').replace(/\\n/g,'<br>')}
function auth(extra={}){return Object.assign({'Content-Type':'application/json','X-API-Key':key()},extra)}
async function req(url,opt={}){const r=await fetch(url,opt);const d=await r.json();if(!r.ok&&!d.ok)throw new Error(d.error||'تعذر تنفيذ الطلب');return d}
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
document.querySelector('#githubStatus').onclick=async()=>{try{const d=await req('/api/github/status',{headers:{'X-API-Key':key()}});document.querySelector('#githubResult').textContent=JSON.stringify(d,null,2)}catch(e){document.querySelector('#githubResult').textContent=e.message}};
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
