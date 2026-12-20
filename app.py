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
from functools import wraps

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


API_KEY = os.environ.get("WEB_API_KEY", "").strip()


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
    ensure_booted()
    ai = _holder["ai"]
    if ai is None:
        return jsonify(ok=False, providers=[], error=_holder["error"] or "البوت لسه بيقوم"), 503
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
    ensure_booted()
    ai = _holder["ai"]
    if ai is None:
        return jsonify(ok=False, error=_holder["error"] or "الخدمة الذكية ما زالت تعمل"), 503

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
    ensure_booted()
    ai = _holder["ai"]
    if ai is None:
        return jsonify(ok=False, error=_holder["error"] or "الخدمة الذكية ما زالت تعمل"), 503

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


@app.get("/")
def index():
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
