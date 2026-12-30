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
from pathlib import Path

from flask import abort, redirect, render_template_string, request

import accounts
import commerce
import notify

TOKEN_TTL = 1800
PAY_TTL = 7 * 86400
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


def secret_token(user_id: int, channel_id: int, ts: int) -> str:
    """توكن لينك الباسورد: مربوط بالمستخدم والقناة والوقت."""
    key = _setup_key()
    if not key:
        return ""
    raw = f"secret:{int(user_id)}:{int(channel_id)}:{int(ts)}"
    return hmac.new(key.encode(), raw.encode(), "sha256").hexdigest()[:32]


def secret_link(user_id: int, channel_id: int) -> str:
    """لينك لمرة واحدة لكتابة باسورد القناة — الباسورد مايتكتبش في الشات أبدًا."""
    pub = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not pub or not _setup_key():
        return ""
    ts = int(time.time())
    tok = secret_token(user_id, channel_id, ts)
    if not tok:
        return ""
    return f"{pub}/secret/{tok}?u={int(user_id)}&c={int(channel_id)}&t={ts}"


def _check_secret(token: str, user_id: str, channel_id: str, ts: str) -> bool:
    if not _setup_key() or not user_id.isdigit() or not channel_id.isdigit() or not ts.isdigit():
        return False
    if abs(time.time() - int(ts)) > 3600:
        return False
    want = secret_token(int(user_id), int(channel_id), int(ts))
    return bool(want) and hmac.compare_digest(want, token)


def _check(token: str, user_id: str, ts: str) -> bool:
    if not _setup_key() or not user_id.isdigit() or not ts.isdigit():
        return False
    if abs(time.time() - int(ts)) > TOKEN_TTL:
        return False
    return hmac.compare_digest(token, token_for(int(user_id), int(ts)))


def pay_token_for(user_id: int, ts: int) -> str:
    return hmac.new(_setup_key().encode(), f"pay:{user_id}:{ts}".encode(), "sha256").hexdigest()[:32]


def pay_link(user_id: int) -> str:
    """لينك دفع القناة التانية — صالح ٧ أيام."""
    pub = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not _setup_key() or not pub:
        return ""
    ts = int(time.time())
    return f"{pub}/pay/{pay_token_for(user_id, ts)}?u={user_id}&t={ts}"


def _check_pay(token: str, user_id: str, ts: str) -> bool:
    if not _setup_key() or not user_id.isdigit() or not ts.isdigit():
        return False
    if abs(time.time() - int(ts)) > PAY_TTL:
        return False
    return hmac.compare_digest(token, pay_token_for(int(user_id), int(ts)))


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


def _paywall(url: str) -> str:
    """صفحة بسيطة بتقول إن القناة التانية مدفوعة وبتودّي على صفحة الدفع."""
    href = url or "/"
    return ("<html dir=rtl><meta charset=utf-8><body style='font-family:system-ui;padding:28px;"
            "background:#060a16;color:#eef2fb'><h3>القناة التانية بـ٢ دولار مرة واحدة.</h3>"
            "<p style='color:#8b96b2;line-height:1.9'>القناة الأولى مجانية. التانية دفعة واحدة "
            "٢ دولار، وأول ما الدفع يتأكد هتوصلك صفحة بيانات القناة الجديدة.</p>"
            f"<p><a style='color:#57a0ff;font-weight:700' href='{href}'>صفحة الدفع</a></p>"
            "</body></html>")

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

PAY = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>دفع القناة التانية — زكاي</title>
<style>body{background:#060a16;color:#eef2fb;font-family:"Segoe UI",Tahoma,system-ui;margin:0}
.wrap{max-width:560px;margin:0 auto;padding:30px 20px 60px}h1{font-size:23px;margin:12px 0 6px}
p{color:#8b96b2;line-height:1.9;font-size:14.5px}.price{font-size:30px;font-weight:800;color:#57a0ff;margin:14px 0}
.box{background:#0e1526;border:1px solid #1d2740;border-radius:14px;padding:16px;margin-top:16px}
label.m{display:flex;gap:10px;align-items:center;padding:11px 12px;border:1px solid #1d2740;
border-radius:11px;margin-bottom:8px;background:#0a1120;cursor:pointer;font-size:14.5px}
label.m input{width:auto;accent-color:#2f6bff}label.m b{color:#eef2fb}label.m span{color:#8b96b2;font-size:13px}
input[type=text],input[type=tel]{width:100%;background:#0a1120;border:1px solid #1d2740;border-radius:11px;
padding:12px;color:#eef2fb;font-family:inherit;font-size:15px;margin-top:6px}
input[type=file]{width:100%;color:#8b96b2;font-size:13px;margin-top:8px}
button{margin-top:18px;width:100%;border:0;border-radius:12px;padding:14px;font-weight:700;
background:linear-gradient(135deg,#2f6bff,#57a0ff);color:#fff;font-size:16px;font-family:inherit;cursor:pointer}
.ok{margin-top:16px;padding:14px;border-radius:12px;background:rgba(49,208,170,.1);
border:1px solid rgba(49,208,170,.35);color:#31d0aa;font-size:14px;line-height:1.8}
.note{margin-top:14px;font-size:12.5px;color:#8b96b2;border-inline-start:2px solid #2f6bff;
padding-inline-start:10px;line-height:1.9}</style></head><body><div class="wrap">
<h1>القناة التانية</h1>
<p>قناتك الأولى شغالة. القناة التانية دفعة واحدة.</p>
<div class="price">{{ price }}</div>
{% if done %}<div class="ok">وصل طلبك ✅ — الإدارة هتراجع التحويل وتأكد الدفع، وأول ما يتأكد هيوصلك لينك بيانات القناة على تليجرام.</div>{% endif %}
<form class="box" method="post" enctype="multipart/form-data">
<p style="margin:0 0 10px;color:#eef2fb;font-size:14px">اختار طريقة الدفع:</p>
{% for m in methods %}
<label class="m"><input type="radio" name="method" value="{{ m.name }}" {% if loop.first %}checked{% endif %}>
<span><b>{{ m.label }}</b>{% if m.value %}<br><span dir="ltr">{{ m.value }}</span>{% endif %}</span></label>
{% endfor %}
{% if not methods %}<p style="color:#ff9b9b">مفيش طريقة دفع مفعّلة دلوقتي — كلّم الإدارة.</p>{% endif %}
<p style="margin:16px 0 0;color:#eef2fb;font-size:14px">رقم المُحوِّل أو اسم الحساب</p>
<input type="text" name="sender" required placeholder="مثال: 0100xxxxxxx / @account">
<p style="margin:16px 0 0;color:#eef2fb;font-size:14px">صورة التحويل</p>
<input type="file" name="photo" accept="image/*" required>
<button type="submit">أنا حوّلت — ابعت الطلب</button>
</form>
<div class="note">مفيش أي حاجة بتتفتح أوتوماتيك. الإدارة بتراجع الصورة والرقم وبعدين تدوس تأكيد.
الصورة بتتبعت للإدارة بس ومش بتظهر في أي مكان تاني.</div>
</div></body></html>"""


SECRET_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>باسورد القناة</title>
<style>body{font-family:system-ui,sans-serif;background:#060a16;color:#eef2fb;padding:28px;max-width:520px;margin:auto}
input{width:100%;padding:14px;border-radius:12px;border:1px solid #23304d;background:#0d1426;color:#eef2fb;font-size:16px}
button{margin-top:14px;width:100%;padding:14px;border-radius:12px;border:0;background:#3b82f6;color:#fff;font-size:16px}
.err{color:#fca5a5;margin-top:10px}.ok{color:#86efac;margin-top:10px}.note{color:#94a3b8;font-size:13px;margin-top:14px;line-height:1.7}</style>
</head><body>
<h2>باسورد القناة</h2>
<p class="note">اللينك ده لمرة واحدة وصالح ساعة. الباسورد بيتخزن مشفّر ومش بيظهر تاني، ومتقدرش تمسحه غير من البوت.</p>
{% if saved %}<p class="ok">تم الحفظ ✅</p>{% endif %}
{% if error %}<p class="err">{{ error }}</p>{% endif %}
{% if not saved %}
<form method="post">
<input type="password" name="password" placeholder="اكتب باسورد القناة" required autofocus>
<button type="submit">حفظ</button>
</form>
{% endif %}
</body></html>"""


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
        # القناة الأولى مجانية. التانية بـ٢ دولار مرة واحدة، وبعد كده مفيش تالتة.
        existing = accounts.channels(email)
        if len(existing) >= 2:
            return BAD % "عندك قناتين خلاص — الحد الأقصى قناتين.", 409
        if existing and not accounts.second_channel_state(email).get("unlocked"):
            return _paywall(pay_link(int(user_id))), 402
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

    @app.get("/secret/<token>")
    def secret_page(token: str):
        user_id = request.args.get("u", "").strip()
        channel_id = request.args.get("c", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check_secret(token, user_id, channel_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته — اطلب لينك جديد من البوت", 404
        if _kv_get(f"secretused:{token}"):
            return BAD % "اللينك ده اتستخدم خلاص — لو محتاج تغيّر الباسورد اطلب لينك جديد", 410
        return render_template_string(SECRET_PAGE, error="")

    @app.post("/secret/<token>")
    def secret_save(token: str):
        user_id = request.args.get("u", "").strip()
        channel_id = request.args.get("c", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check_secret(token, user_id, channel_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته — اطلب لينك جديد من البوت", 404
        if _kv_get(f"secretused:{token}"):
            return BAD % "اللينك ده اتستخدم خلاص", 410
        password = (request.form.get("password") or "")[:200]
        if len(password) < 4:
            return render_template_string(SECRET_PAGE, error="الباسورد قصير جدًا"), 400
        ok = accounts.save_secret(int(channel_id), password)
        if not ok:
            return BAD % "حصلت مشكلة في الحفظ، جرّب تاني", 502
        _kv_put(f"secretused:{token}", str(int(time.time())))
        _notify(int(user_id), "اتخزن الباسورد مشفر ✅ مش هيظهر تاني. "
                              "لو عايز تمسحه ابعت «امسح الباسورد» في أي وقت.")
        return render_template_string(SECRET_PAGE, error="", saved=True)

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
        try:
            data = story.build(topic)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}, 502
        story.REGISTRY[job_id] = data
        return {"ok": True, "job": job_id, "dur": data["dur"], "sentences": len(data["sentences"]),
                "images": len(data["images"]), "script": data["script"]}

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

    def _enabled_methods() -> list:
        cfg = commerce.pay_config()
        out = []
        for name in commerce.METHODS:
            item = cfg["methods"].get(name) or {}
            if item.get("enabled"):
                out.append({"name": name, "label": commerce.METHOD_LABELS.get(name, name),
                            "value": item.get("value") or ""})
        return out

    @app.get("/pay/<token>")
    def pay_page(token: str):
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check_pay(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته — اطلب لينك جديد من البوت.", 404
        country = _kv_get(f"country:{user_id}") or "EG"
        price = accounts.price_for(country)["label"]
        return render_template_string(PAY, price=price, methods=_enabled_methods(),
                                      done=request.args.get("done") == "1")

    @app.post("/pay/<token>")
    def pay_save(token: str):
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check_pay(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته — اطلب لينك جديد من البوت.", 404
        methods = {item["name"] for item in _enabled_methods()}
        method = (request.form.get("method") or "").strip()
        if method not in methods:
            return BAD % "طريقة الدفع دي مش مفعّلة.", 400
        sender = (request.form.get("sender") or "").strip()[:120]
        if not sender:
            return BAD % "اكتب رقم المُحوِّل الأول.", 400
        photo = request.files.get("photo")
        path = ""
        if photo and photo.filename:
            mime = (photo.mimetype or "").lower()
            if not mime.startswith("image/"):
                return BAD % "الملف لازم يكون صورة التحويل.", 400
            data = photo.read()
            if len(data) > 8 * 1024 * 1024:
                return BAD % "الصورة كبيرة أوي (أقصى ٨ ميجا).", 400
            folder = Path(os.environ.get("WORKSPACE_PATH") or "workspace") / "payments"
            folder.mkdir(parents=True, exist_ok=True)
            ext = ".jpg" if "jpeg" in mime else "." + (mime.split("/")[-1] or "png")[:4]
            name = f"pay-{int(time.time())}-{secrets.token_hex(4)}{ext}"
            (folder / name).write_bytes(data)
            path = str(folder / name)
        if not path:
            return BAD % "ارفع صورة التحويل.", 400
        country = _kv_get(f"country:{user_id}") or "EG"
        info = accounts.price_for(country)
        email = _email_for(user_id, "")
        pid = commerce.request_payment(email, user_id, amount_usd=float(info.get("usd") or 2),
                                       currency=info.get("currency") or "USD",
                                       method=method, sender_ref=sender, photo_path=path)
        if pid:
            _kv_put(f"buyreq:{email}", json.dumps({"ref": sender, "at": int(time.time()),
                                                   "tg": user_id, "payment": pid},
                                                  ensure_ascii=False))
            notify.notify_admin_payment(pid)
        return redirect(request.path + f"?u={user_id}&t={ts}&done=1")

    @app.get("/buy/<token>")
    def buy_page(token: str):
        """اللينك القديم — بيوَدّي على صفحة الدفع الجديدة."""
        user_id = request.args.get("u", "").strip()
        ts = request.args.get("t", "").strip()
        if not _check(token, user_id, ts):
            return BAD % "اللينك ده انتهت صلاحيته — اطلب لينك جديد من البوت.", 404
        target = pay_link(int(user_id))
        return redirect(target or (request.path + f"?u={user_id}&t={ts}"))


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
<p>عندك دلوقتي <b class="big">{{ counts }}</b> إحالة. فاضلك {{ left }} لحد الفيديو الزيادة. الإحالات من غير سقف — كل ما تزيد، الفيديوهات اليومية تزيد.</p>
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
        # النقاط للمُحيل بس — المُحال بيدخل عادي وياخد فترته المجانية
        try:
            owner_tg = (_kv_get(f"refowner:{code}") or "").strip()
            if owner_tg.isdigit():
                import points_core  # noqa: PLC0415
                pts = int(points_core.config().get("referral_points") or 0)
                if pts > 0:
                    points_core.grant(int(owner_tg), pts, "referral", ref=email)
        except Exception:  # noqa: BLE001
            pass


def remember_ref_owner(code: str, tg_id: int) -> None:
    """بيربط كود الإحالة بصاحب البوت اللي بعته، عشان النقاط توصل له."""
    if code and str(tg_id).isdigit():
        _kv_put(f"refowner:{code.strip().upper()}", str(int(tg_id)))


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
