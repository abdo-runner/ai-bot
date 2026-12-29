"""ZakAI onboarding: secure channel-data page, second channel, referrals.

اللينك اللي البوت بيبعته بيودي هنا (/join/<token>) — صالح ٣٠ دقيقة ومرة واحدة.
الباسورد بيتخزن مشفّر في channel_secrets عن طريق accounts.py، ومش بيعدي في تليجرام خالص.

الراوتر بيتسجل من site_pages.register(app) عشان مفيش تعديل في app.py.
"""
from __future__ import annotations

import asyncio
import hmac
import secrets
import json
import os
import time

from flask import abort, redirect, render_template_string, request

import accounts

TOKEN_TTL = 1800
BOT_USERNAME = (os.environ.get("BOT_USERNAME") or "numbersProOn_bot").strip().lstrip("@")


# ------------------------------------------------------------------ helpers
def _setup_key() -> str:
    return os.environ.get("SETUP_KEY", "").strip()


def token_for(user_id: int, ts: int) -> str:
    return hmac.new(_setup_key().encode(), f"chan:{user_id}:{ts}".encode(), "sha256").hexdigest()[:32]


def link(user_id: int) -> str:
    """لينك صفحة بيانات القناة — صالح ٣٠ دقيقة ومرة واحدة."""
    pub = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not _setup_key() or not pub:
        return ""
    ts = int(time.time())
    return f"{pub}/join/{token_for(user_id, ts)}?u={user_id}&t={ts}"


def _check(token: str, user_id: str, ts: str) -> bool:
    if not _setup_key() or not user_id.isdigit() or not ts.isdigit():
        return False
    if abs(time.time() - int(ts)) > TOKEN_TTL:
        return False
    return hmac.compare_digest(token, token_for(int(user_id), int(ts)))


def _conn():
    return accounts._db()


def _kv_get(key: str) -> str:
    conn = _conn()
    if conn is None:
        return ""
    rows = accounts._rows(conn, "SELECT value FROM key_values WHERE key = ?", (key,))
    return (rows[0]["value"] or "") if rows else ""


def _kv_put(key: str, value: str) -> None:
    conn = _conn()
    if conn is None:
        return
    if accounts._rows(conn, "SELECT value FROM key_values WHERE key = ?", (key,)):
        accounts._exec(conn, "UPDATE key_values SET value = ? WHERE key = ?", (value, key))
    else:
        accounts._exec(conn, "INSERT INTO key_values (key, value) VALUES (?,?)", (key, value))


def _notify(chat_id: int, text: str) -> None:
    try:
        from app import _holder  # noqa: PLC0415
        bot = _holder.get("bot")
        if bot and chat_id:
            bot.send_message(int(chat_id), text)
    except Exception:  # noqa: BLE001
        pass


def _notify_admin(text: str) -> None:
    try:
        admin = int(os.environ.get("ADMIN_ID") or 0)
    except ValueError:
        admin = 0
    if admin:
        _notify(admin, text)


def _email_for(tg_id: str, form_email: str) -> str:
    email = (form_email or "").strip().lower()
    return email if "@" in email else f"tg{tg_id}@zakai.local"


# --------------------------------------------------------------------- page
PAGE = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>بيانات القناة — زكاي</title>
<style>
:root{--bg:#060a16;--panel:#0e1526;--line:#1d2740;--txt:#eef2fb;--mut:#8b96b2;
--acc:#2f6bff;--acc2:#57a0ff;--ok:#31d0aa}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--txt);font-family:"Segoe UI",Tahoma,system-ui,sans-serif;
background-image:radial-gradient(760px 420px at 88% -8%,rgba(47,107,255,.28),transparent 62%);min-height:100vh}
.wrap{max-width:580px;margin:0 auto;padding:34px 20px 64px}
.logo{display:flex;align-items:center;gap:10px;margin-bottom:22px}
.mark{width:38px;height:38px;border-radius:11px;background:linear-gradient(135deg,var(--acc),var(--acc2));
display:grid;place-items:center;font-weight:800;font-size:19px;color:#fff;box-shadow:0 6px 20px rgba(47,107,255,.45)}
.brand{font-weight:800;font-size:18px;letter-spacing:.2px}
.badge{display:inline-flex;gap:8px;align-items:center;font-size:13px;color:var(--mut);
border:1px solid var(--line);padding:6px 12px;border-radius:999px;background:rgba(255,255,255,.03)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--ok);box-shadow:0 0 10px var(--ok)}
h1{font-size:25px;margin:18px 0 6px}
p.sub{color:var(--mut);font-size:14px;margin-bottom:20px;line-height:1.7}
label{display:block;font-size:13px;color:var(--mut);margin:15px 0 6px}
input,textarea,select{width:100%;background:#0a1120;border:1px solid var(--line);border-radius:12px;
padding:12px 14px;color:var(--txt);font-family:inherit;font-size:15px}
textarea{min-height:92px;resize:vertical}
button{margin-top:22px;width:100%;border:0;border-radius:12px;padding:14px;font-size:16px;font-weight:700;
background:linear-gradient(135deg,var(--acc),var(--acc2));color:#fff;cursor:pointer;font-family:inherit}
.note{margin-top:18px;font-size:12px;color:var(--mut);border-inline-start:2px solid var(--acc);padding-inline-start:10px;line-height:1.8}
.ok{margin-top:16px;padding:14px;border-radius:12px;background:rgba(49,208,170,.1);
border:1px solid rgba(49,208,170,.35);color:var(--ok);font-size:14px}
</style></head><body><div class="wrap">
<div class="logo"><div class="mark">Z</div><div class="brand">زكاي</div></div>
<span class="badge"><span class="dot"></span> لينك آمن — بياناتك مش بتظهر في تليجرام</span>
<h1>بيانات قناتك</h1>
<p class="sub">اكتب بيانات القناة اللي زكاي هيديرها. الباسورد بيتخزن مشفّر، ومحدش بيشوفه غير وقت النشر.</p>
{% if saved %}<div class="ok">وصلت بيانات قناتك ومتخزنة مشفرة ✅ — رجع لتليجرام وكمّل.</div>{% endif %}
<form method="post" autocomplete="off">
  <label>المنصة</label>
  <select name="platform">
    <option value="youtube">يوتيوب</option>
    <option value="facebook">فيسبوك</option>
    <option value="instagram">إنستجرام</option>
    <option value="tiktok">تيك توك</option>
    <option value="telegram">تليجرام</option>
    <option value="x">X (تويتر)</option>
  </select>
  <label>اسم القناة</label>
  <input name="channel_name" required placeholder="مثال: الربح من الإنترنت">
  <label>لينك القناة</label>
  <input name="channel_url" placeholder="https://youtube.com/@...">
  <label>إيميل الحساب</label>
  <input name="email" type="email" placeholder="name@example.com">
  <label>باسورد الحساب</label>
  <input name="password" type="password" placeholder="بيتشفر على طول">
  <label>نوع المحتوى</label>
  <input name="niche" placeholder="قصص دينية، كورة، أخبار...">
  <label>البلد / الجمهور</label>
  <input name="country" placeholder="مصر">
  <label>ملاحظات لزكاي</label>
  <textarea name="notes" placeholder="أسلوب الكلام، طول الفيديو، ميعاد النشر"></textarea>
  <button type="submit">حفظ البيانات</button>
</form>
<div class="note">اللينك ده صالح ٣٠ دقيقة ومرة واحدة. الباسورد مشفّر بمفتاح على السيرفر، ومش بيتبعت في أي رسالة.</div>
</div></body></html>"""

BAD = """<html dir="rtl"><meta charset=utf-8><body style="font-family:system-ui;padding:28px;background:#060a16;color:#eef2fb">
<h3>%s</h3><p style="color:#8b96b2">اطلب لينك جديد من البوت.</p></body></html>"""

BUY = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>قناة تانية — زكاي</title>
<style>body{background:#060a16;color:#eef2fb;font-family:"Segoe UI",Tahoma,system-ui;margin:0}
.wrap{max-width:560px;margin:0 auto;padding:34px 20px}h1{font-size:24px;margin:14px 0 8px}
p{color:#8b96b2;line-height:1.9;font-size:15px}.price{font-size:30px;font-weight:800;color:#57a0ff;margin:18px 0}
.box{background:#0e1526;border:1px solid #1d2740;border-radius:14px;padding:18px;margin-top:18px}
input,textarea{width:100%;background:#0a1120;border:1px solid #1d2740;border-radius:12px;padding:12px;color:#eef2fb;font-family:inherit}
button{margin-top:16px;width:100%;border:0;border-radius:12px;padding:14px;font-weight:700;
background:linear-gradient(135deg,#2f6bff,#57a0ff);color:#fff;font-size:16px;font-family:inherit}
.ok{margin-top:16px;padding:14px;border-radius:12px;background:rgba(49,208,170,.1);border:1px solid rgba(49,208,170,.35);color:#31d0aa}</style>
</head><body><div class="wrap">
<h1>قناة تانية</h1>
<p>قناتك الأولى شغالة. القناة التانية بـ{{ price }}.</p>
<div class="price">{{ price }}</div>
{% if done %}<div class="ok">وصل طلبك ✅ — هنأكد الدفع وتبعتلك لينك بيانات القناة على تليجرام.</div>{% endif %}
<div class="box">
<form method="post">
<label style="font-size:13px;color:#8b96b2">رقم التحويل أو اسم الحساب اللي حوّلت منه</label>
<input name="ref" placeholder="مثال: 0100xxxxxxx / @account" required>
<button type="submit">أنا حوّلت — أكّد الدفع</button>
</form>
</div>
<p style="margin-top:18px;font-size:13px">طرق الدفع بتتظبط يدويًا دلوقتي. أول ما الدفع يتأكد، البوت بيبعتلك لينك بيانات القناة الجديدة صالح ٣٠ دقيقة.</p>
</div></body></html>"""


# ------------------------------------------------------------------- routes
def register(app) -> None:
    @app.get("/join/<token>")
    def join_page(token: str):
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته", 404
        if _kv_get(f"joinused:{token}"):
            return BAD % "اللينك ده اتستخدم خلاص", 410
        return render_template_string(PAGE, saved=request.args.get("saved") == "1")

    @app.post("/join/<token>")
    def join_save(token: str):
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته", 404
        if _kv_get(f"joinused:{token}"):
            return BAD % "اللينك ده اتستخدم خلاص", 410
        f = {k: (request.form.get(k) or "").strip()[:300]
             for k in ("platform", "channel_name", "channel_url", "niche", "notes",
                       "country", "email")}
        password = (request.form.get("password") or "")[:200]
        if not f["channel_name"]:
            return redirect(request.path + f"?u={user_id}&t={ts}&saved=0")
        email = _email_for(user_id, f.get("email", ""))
        cid = accounts.add_channel(email, f.get("platform") or "youtube", f["channel_name"],
                                   f.get("channel_url", ""), f.get("niche", ""),
                                   f.get("country", ""), f.get("notes", ""))
        if cid is None:
            return ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;"
                    "padding:28px;background:#060a16;color:#eef2fb'><h3>حصلت مشكلة في الحفظ، "
                    "جرّب تاني</h3></body></html>"), 502
        if password:
            accounts.save_secret(cid, password)
        _kv_put(f"joinused:{token}", str(int(time.time())))
        _count_referral(user_id, email)
        _notify(int(user_id),
                "وصلت بيانات قناتك ومتخزنة مشفرة ✅\n\nعايز محتوى إيه؟")
        return redirect(request.path + f"?u={user_id}&t={ts}&saved=1")

    @app.get("/api/backup")
    def api_backup():
        """نسخة كاملة من الداتابيز قبل أي ديبلوي فيه تغيير في المخطط."""
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        conn = _conn()
        if conn is None:
            return {"ok": False, "error": "no db"}, 503
        out = {}
        for row in accounts._rows(conn, "SELECT name FROM sqlite_master WHERE type='table'"):
            name = row["name"]
            out[name] = accounts._rows(conn, f'SELECT * FROM "{name}"')
        return {"ok": True, "at": int(time.time()), "tables": out}

    @app.get("/api/admin/stats")
    def api_admin_stats():
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import commerce  # noqa: PLC0415
        data = commerce.stats()
        data["ok"] = True
        return data

    _TTS_LAST = {"path": "", "at": 0}

    @app.get("/api/tts-test")
    @app.post("/api/tts-test")
    def api_tts_test():
        """اختبار الصوت: نداء Gemini واحد متصل + توقيتات الجمل (مجاني بس)."""
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import voice  # noqa: PLC0415
        _p = request.get_json(silent=True) or {}
        text = (request.args.get("text") or request.form.get("text") or _p.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "مفيش نص"}, 400
        voice_name = (request.args.get("voice") or voice.VOICE).strip()
        try:
            info = voice.synthesize(text, voice_name)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}, 502
        _TTS_LAST["path"] = info["wav_path"]
        _TTS_LAST["at"] = int(time.time())
        return {"ok": True, "dur": info["dur"], "wpm": info["words_per_min"],
                "voice": info["voice"], "sentences": len(info["sentences"]),
                "first": info["sentences"][:2], "last": info["sentences"][-1:]}

    @app.get("/api/tts-wav")
    def api_tts_wav():
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        path = _TTS_LAST.get("path") or ""
        if not path or not os.path.exists(path):
            return {"ok": False, "error": "مفيش ملف"}, 404
        from flask import send_file  # noqa: PLC0415
        return send_file(path, mimetype="audio/wav", as_attachment=True,
                         download_name="zakai-voice.wav")

    @app.post("/api/story/build")
    def api_story_build():
        """يبني فيديو قصة: سكربت + صوت واحد + صورة لكل جملة. (مجاني بس)"""
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import story  # noqa: PLC0415
        _p = request.get_json(silent=True) or {}
        topic = (request.form.get("topic") or _p.get("topic") or request.args.get("topic") or "").strip()
        if not topic:
            return {"ok": False, "error": "مفيش موضوع"}, 400
        job_id = secrets.token_hex(6)
        story.STATUS[job_id] = {"status": "running", "step": "script", "started": int(time.time())}

        def _work():
            try:
                story.STATUS[job_id]["step"] = "voice"
                data = story.build(topic)
                story.REGISTRY[job_id] = data
                story.STATUS[job_id].update(status="done", step="done", dur=data["dur"],
                                            sentences=len(data["sentences"]),
                                            images=len(data["images"]), script=data["script"])
            except Exception as exc:  # noqa: BLE001
                story.STATUS[job_id].update(status="error",
                                            error=f"{type(exc).__name__}: {str(exc)[:300]}")

        import threading  # noqa: PLC0415
        threading.Thread(target=_work, daemon=True).start()
        return {"ok": True, "job": job_id, "status": "running"}

    @app.get("/api/story/status")
    def api_story_status():
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import story  # noqa: PLC0415
        info = story.STATUS.get(request.args.get("id") or "")
        if not info:
            return {"ok": False, "error": "مفيش جوب"}, 404
        out = dict(info)
        out["ok"] = True
        return out

    @app.get("/api/story/manifest")
    def api_story_manifest():
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import story  # noqa: PLC0415
        job_id = request.args.get("id") or ""
        data = story.REGISTRY.get(job_id)
        if not data:
            return {"ok": False, "error": "مفيش جوب"}, 404
        base = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
        k = _setup_key()
        return {"ok": True, "id": job_id, "dur": data["dur"], "topic": data["topic"],
                "sentences": data["sentences"],
                "wav": f"{base}/api/story/wav?id={job_id}&key={k}",
                "images": [f"{base}/api/story/img?id={job_id}&n={i}&key={k}"
                           for i in range(len(data["images"]))]}

    @app.get("/api/story/wav")
    def api_story_wav():
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import story  # noqa: PLC0415
        data = story.REGISTRY.get(request.args.get("id") or "") or {}
        path = data.get("wav_path") or ""
        if not path or not os.path.exists(path):
            return {"ok": False, "error": "مفيش صوت"}, 404
        from flask import send_file  # noqa: PLC0415
        return send_file(path, mimetype="audio/wav", as_attachment=True, download_name="voice.wav")

    @app.get("/api/story/img")
    def api_story_img():
        if not _setup_key() or request.args.get("key") != _setup_key():
            abort(403)
        import story  # noqa: PLC0415
        data = story.REGISTRY.get(request.args.get("id") or "") or {}
        try:
            n = int(request.args.get("n") or 0)
            path = data["images"][n]
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "مفيش صورة"}, 404
        if not os.path.exists(path):
            return {"ok": False, "error": "مفيش صورة"}, 404
        from flask import send_file  # noqa: PLC0415
        return send_file(path, mimetype="image/png", as_attachment=True,
                         download_name=f"scene{n}.png")

    @app.get("/r/<code>")
    def referral_page(code: str):
        owner = _owner_for_code(code)
        if not owner:
            return BAD % "كود الإحالة مش معروف", 404
        counts = accounts.referral_count(owner)
        step = int(accounts.plans().get("per_referral_step") or 10)
        return render_template_string(
            REF_PAGE, code=code, counts=counts, step=step,
            bot=BOT_USERNAME, left=max(0, step - counts % step))

    @app.get("/buy/<token>")
    def buy_page(token: str):
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته", 404
        email = _email_for(user_id, "")
        price = accounts.price_for(_kv_get(f"country:{user_id}") or "EG")["label"]
        return render_template_string(BUY, price=price, done=request.args.get("done") == "1")

    @app.post("/buy/<token>")
    def buy_save(token: str):
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته", 404
        ref = (request.form.get("ref") or "").strip()[:120]
        email = _email_for(user_id, "")
        _kv_put(f"buyreq:{email}", json.dumps({"ref": ref, "at": int(time.time()),
                                               "tg": user_id}, ensure_ascii=False))
        _notify_admin(f"طلب قناة تانية: {email}\nرقم التحويل: {ref or '-'}")
        return redirect(request.path + f"?u={user_id}&t={ts}&done=1")


REF_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>إحالات زكاي</title>
<style>body{background:#060a16;color:#eef2fb;font-family:"Segoe UI",Tahoma,system-ui;margin:0}
.wrap{max-width:560px;margin:0 auto;padding:34px 20px}h1{font-size:24px;margin:12px 0}
p{color:#8b96b2;line-height:1.9;font-size:15px}.big{font-size:34px;font-weight:800;color:#57a0ff}
a.btn{display:block;text-align:center;margin-top:22px;padding:14px;border-radius:12px;text-decoration:none;
background:linear-gradient(135deg,#2f6bff,#57a0ff);color:#fff;font-weight:700}
.box{background:#0e1526;border:1px solid #1d2740;border-radius:14px;padding:18px;margin-top:18px}</style>
</head><body><div class="wrap">
<h1>كل ١٠ إحالات = فيديو زيادة في اليوم</h1>
<p>عندك دلوقتي <b class="big">{{ counts }}</b> إحالة. فاضلك {{ left }} لحد الفيديو الزيادة. الحد الأقصى ٣ فيديوهات في اليوم.</p>
<div class="box">
<p>ابعت اللينك ده لحد يبدأ مع زكاي:</p>
<p style="word-break:break-all;color:#eef2fb">https://t.me/{{ bot }}?start=ref_{{ code }}</p>
</div>
<a class="btn" href="https://t.me/{{ bot }}?start=ref_{{ code }}">افتح تليجرام وابعت اللينك</a>
</div></body></html>"""


# --------------------------------------------------------------- referrals
def _owner_for_code(code: str) -> str:
    conn = _conn()
    if conn is None:
        return ""
    rows = accounts._rows(conn, "SELECT email FROM accounts WHERE referral_code = ?",
                          ((code or "").strip().upper(),))
    return rows[0]["email"] if rows else ""


def _count_referral(tg_id: str, email: str) -> None:
    """الإحالة بتتحسب لما الشخص الجديد يسجّل فعلاً (يحفظ بيانات قناته)."""
    code = (_kv_get(f"refcode:{tg_id}") or "").strip()
    if not code:
        return
    owner = _owner_for_code(code)
    if owner and owner != email:
        accounts.add_referral(owner, email)


def remember_ref(tg_id: int, code: str) -> None:
    if code:
        _kv_put(f"refcode:{tg_id}", code.strip().upper())


def set_country(tg_id: int, country: str) -> None:
    if country:
        _kv_put(f"country:{tg_id}", country.strip().upper()[:2])


# ------------------------------------------------------------ bot messages
def second_channel_offer(email: str, country: str = "EG") -> str:
    info = accounts.price_for(country)
    if info.get("local"):
        return (f"تمام، قناتك الأولى شغالة. القناة التانية بـ٢ دولار "
                f"(حوالي {info['local']} {accounts.CURRENCY_SYMBOL.get(info['currency'], info['currency'])}).")
    return "تمام، قناتك الأولى شغالة. القناة التانية بـ٢ دولار."


def referral_status(email: str) -> str:
    step = int(accounts.plans().get("per_referral_step") or 10)
    counts = accounts.referral_count(email)
    left = max(0, step - counts % step)
    code = accounts.referral_code(email)
    pub = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
    url = f"{pub}/r/{code}" if code and pub else ""
    return (f"كل {step} إحالات بتفتح فيديو زيادة في اليوم. عندك {counts}، فاضلك {left}."
            + (f"\nلينك الإحالة: {url}" if url else ""))
