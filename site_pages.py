"""موقع زكاي — تسجيل ودخول ولوحة حسابات (Flask blueprint جوه نفس الخدمة).

التخزين في Turso عن طريق موديل KeyValue بتاع البوت:
  webuser:<email>  → JSON {email, name, hash, salt, created}
  channel:web:<email> → JSON بيانات القناة
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time

from flask import (Blueprint, abort, redirect, render_template_string, request,
                   session, url_for)

site = Blueprint("site", __name__)


# ---------- تخزين ----------

def _ai():
    from app import _holder  # noqa: PLC0415
    return _holder.get("ai"), _holder.get("loop")


def _kv_get(key: str) -> dict | None:
    ai, loop = _ai()
    if not ai or not loop:
        return None
    import asyncio  # noqa: PLC0415
    try:
        value = asyncio.run_coroutine_threadsafe(ai.KeyValue.fetch(key), loop).result(timeout=15)
    except Exception:  # noqa: BLE001
        return None
    if not value:
        return None
    try:
        return json.loads(value)
    except Exception:  # noqa: BLE001
        return None


def _kv_put(key: str, payload: dict) -> bool:
    ai, loop = _ai()
    if not ai or not loop:
        return False
    import asyncio  # noqa: PLC0415
    try:
        asyncio.run_coroutine_threadsafe(
            ai.KeyValue.put(key, json.dumps(payload, ensure_ascii=False)), loop).result(timeout=15)
        return True
    except Exception:  # noqa: BLE001
        return False


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()


# ---------- واجهة ----------

BASE_CSS = """
:root{--bg:#08090d;--panel:#11141c;--panel2:#151926;--line:#232838;--txt:#eef1f7;--mut:#8b93a7;
--acc:#6d5efc;--acc2:#22d3ee;--ok:#31d0aa;--warn:#f7b955}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--txt);font-family:"Segoe UI",Tahoma,system-ui,sans-serif;
background-image:radial-gradient(900px 500px at 85% -10%,rgba(109,94,252,.20),transparent 60%),
radial-gradient(700px 400px at 5% 5%,rgba(34,211,238,.10),transparent 60%);min-height:100vh}
a{color:inherit;text-decoration:none}
.wrap{max-width:1080px;margin:0 auto;padding:26px 20px 70px}
nav{display:flex;justify-content:space-between;align-items:center;padding:8px 0 26px}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:19px}
.logo{width:32px;height:32px;border-radius:10px;background:linear-gradient(135deg,var(--acc),var(--acc2))}
.btn{border:0;border-radius:12px;padding:12px 20px;font-size:15px;font-weight:700;cursor:pointer;
font-family:inherit;display:inline-block}
.btn.p{background:linear-gradient(135deg,var(--acc),#8b7bff);color:#fff;box-shadow:0 10px 26px rgba(109,94,252,.32)}
.btn.g{background:transparent;color:var(--txt);border:1px solid var(--line)}
h1{font-size:42px;line-height:1.15;letter-spacing:-.5px;margin:14px 0 12px}
h1 span{background:linear-gradient(90deg,var(--acc2),var(--acc));-webkit-background-clip:text;background-clip:text;color:transparent}
p.lead{color:var(--mut);font-size:17px;max-width:620px}
.card{background:linear-gradient(180deg,var(--panel),#0b0d13);border:1px solid var(--line);
border-radius:20px;padding:26px}
label{display:block;font-size:13px;color:var(--mut);margin:14px 0 6px}
input,textarea{width:100%;background:#0d1017;border:1px solid var(--line);border-radius:12px;padding:12px 14px;
color:var(--txt);font-family:inherit;font-size:15px}
textarea{min-height:92px;resize:vertical}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;border:1px solid var(--line);
background:var(--panel2);border-radius:14px;padding:14px 16px;margin-bottom:10px}
.pill{font-size:12px;padding:4px 10px;border-radius:999px;border:1px solid}
.pill.ok{color:var(--ok);border-color:rgba(49,208,170,.35);background:rgba(49,208,170,.08)}
.pill.warn{color:var(--warn);border-color:rgba(247,185,85,.35);background:rgba(247,185,85,.08)}
.mut{color:var(--mut);font-size:13px}
.err{background:rgba(255,107,107,.1);border:1px solid rgba(255,107,107,.35);color:#ff9b9b;
border-radius:12px;padding:12px 14px;margin-top:14px;font-size:14px}
.ok{background:rgba(49,208,170,.1);border:1px solid rgba(49,208,170,.35);color:var(--ok);
border-radius:12px;padding:12px 14px;margin-top:14px;font-size:14px}
@media(max-width:760px){.grid{grid-template-columns:1fr}h1{font-size:32px}}
"""

LAYOUT = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>__TITLE__ — زكاي</title>
<style>__CSS__</style></head><body><div class="wrap">
<nav><a class="brand" href="/"><span class="logo"></span> زكاي</a>
<div style="display:flex;gap:10px;align-items:center">__NAV__</div></nav>
__BODY__
</div></body></html>"""


def page(title: str, body: str, nav: str = "") -> str:
    return (LAYOUT.replace("__TITLE__", title).replace("__CSS__", BASE_CSS)
            .replace("__NAV__", nav).replace("__BODY__", body))


NAV_OUT = ('<a class="btn g" href="/login">دخول</a>'
           '<a class="btn p" href="/signup">أنشئ حساب</a>')
NAV_IN = ('<a class="btn g" href="/app">لوحتي</a>'
          '<a class="btn g" href="/logout">خروج</a>')


# ---------- صفحات ----------

@site.get("/")
def landing():
    body = """
<h1>كل حساباتك وقنواتك في <span>مكان واحد</span></h1>
<p class="lead">سجّل، حط بيانات قناتك، وكلّم زكاي — هو بيجهّز المحتوى وينشر ويرجّعلك اللينك.
مفيش باسوردات في الشات، وكل حاجة متخزنة ومشفّرة.</p>
<div style="display:flex;gap:12px;margin-top:22px">
  <a class="btn p" href="/signup">ابدأ مجانًا</a>
  <a class="btn g" href="/login">عندي حساب</a>
</div>
<div class="grid" style="margin-top:34px">
  <div class="card"><h3 style="margin-bottom:8px">حساباتك منظمة</h3>
    <p class="mut">يوتيوب، فيسبوك، تيك توك وأي سوشيال — حالة كل حساب وإذنه في مكان واحد.</p></div>
  <div class="card"><h3 style="margin-bottom:8px">مساعد واحد</h3>
    <p class="mut">زكاي بيكتب السكربت، يعمل الفيديو، وينشر — ويرجّعلك اللينك في التليجرام.</p></div>
</div>
"""
    nav = NAV_IN if session.get("site_user") else NAV_OUT
    return page("الرئيسية", body, nav)


@site.route("/signup", methods=["GET", "POST"])
def signup():
    error = ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        name = (request.form.get("name") or "").strip()[:60]
        password = request.form.get("password") or ""
        if "@" not in email or len(email) < 6:
            error = "اكتب إيميل صح."
        elif len(password) < 6:
            error = "الباسورد لازم ٦ حروف على الأقل."
        elif _kv_get(f"webuser:{email}"):
            error = "الإيميل ده متسجل قبل كده — ادخل من صفحة الدخول."
        else:
            salt = secrets.token_hex(8)
            record = {"email": email, "name": name or email.split("@")[0],
                      "salt": salt, "hash": _hash(password, salt), "created": int(time.time())}
            if not _kv_put(f"webuser:{email}", record):
                error = "حصلت مشكلة في الحفظ، جرّب تاني."
            else:
                session["site_user"] = email
                return redirect(url_for("site.dashboard"))
    body = f"""
<div class="card" style="max-width:520px;margin:20px auto">
  <h2>إنشاء حساب</h2>
  <p class="mut" style="margin-top:6px">مفتوح للجميع — من غير دعوة.</p>
  {f'<div class="err">{error}</div>' if error else ''}
  <form method="post">
    <label>الاسم</label><input name="name" placeholder="اسمك">
    <label>الإيميل</label><input name="email" type="email" required placeholder="name@example.com">
    <label>الباسورد</label><input name="password" type="password" required placeholder="٦ حروف على الأقل">
    <button class="btn p" style="width:100%;margin-top:20px">إنشاء الحساب</button>
  </form>
  <p class="mut" style="margin-top:14px">عندك حساب؟ <a href="/login" style="color:var(--acc2)">ادخل</a></p>
</div>
"""
    return page("إنشاء حساب", body, NAV_OUT)


@site.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        record = _kv_get(f"webuser:{email}")
        if not record or not hmac.compare_digest(record.get("hash", ""), _hash(password, record.get("salt", ""))):
            error = "الإيميل أو الباسورد غلط."
        else:
            session["site_user"] = email
            return redirect(url_for("site.dashboard"))
    body = f"""
<div class="card" style="max-width:520px;margin:20px auto">
  <h2>دخول</h2>
  {f'<div class="err">{error}</div>' if error else ''}
  <form method="post">
    <label>الإيميل</label><input name="email" type="email" required>
    <label>الباسورد</label><input name="password" type="password" required>
    <button class="btn p" style="width:100%;margin-top:20px">دخول</button>
  </form>
  <p class="mut" style="margin-top:14px">مفيش حساب؟ <a href="/signup" style="color:var(--acc2)">أنشئ واحد</a></p>
</div>
"""
    return page("دخول", body, NAV_OUT)


@site.get("/logout")
def logout():
    session.pop("site_user", None)
    return redirect(url_for("site.landing"))


def _current() -> str:
    email = session.get("site_user")
    if not email:
        abort(redirect(url_for("site.login")))
    return email


@site.route("/app", methods=["GET", "POST"])
def dashboard():
    email = session.get("site_user")
    if not email:
        return redirect(url_for("site.login"))
    record = _kv_get(f"webuser:{email}") or {"name": email}
    saved = False
    if request.method == "POST":
        fields = {k: (request.form.get(k) or "").strip()[:300] for k in
                  ("channel_name", "channel_url", "niche", "country", "notes")}
        if fields["channel_name"]:
            saved = _kv_put(f"channel:web:{email}", fields)
    channel = _kv_get(f"channel:web:{email}") or {}
    val = lambda k: (channel.get(k) or "").replace('"', "&quot;")  # noqa: E731
    body = f"""
<h2>أهلاً {record.get('name', email)}</h2>
<p class="mut" style="margin-top:6px">من هنا تدير قناتك وحساباتك.</p>
{'<div class="ok">البيانات اتحفظت ✅</div>' if saved else ''}
<div class="grid" style="margin-top:22px">
  <div class="card">
    <h3 style="margin-bottom:10px">الحسابات</h3>
    <div class="row"><div>يوتيوب<div class="mut">قناة {val('channel_name') or 'لسه مش متحددة'}</div></div>
      <span class="pill {'ok' if val('channel_url') else 'warn'}">{'متصل' if val('channel_url') else 'محتاج بيانات'}</span></div>
    <div class="row"><div>فيسبوك<div class="mut">صفحة</div></div><span class="pill warn">محتاج إذن</span></div>
    <div class="row"><div>تيك توك<div class="mut">حساب</div></div><span class="pill warn">محتاج إذن</span></div>
    <p class="mut" style="margin-top:10px">مفيش أي باسورد أو توكن معروض هنا — حالة بس.</p>
  </div>
  <div class="card">
    <h3 style="margin-bottom:10px">بيانات القناة</h3>
    <form method="post">
      <label>اسم القناة</label><input name="channel_name" value="{val('channel_name')}" required>
      <label>لينك القناة</label><input name="channel_url" value="{val('channel_url')}" placeholder="https://youtube.com/@...">
      <label>نوع المحتوى</label><input name="niche" value="{val('niche')}">
      <label>البلد</label><input name="country" value="{val('country') or 'مصر'}">
      <label>ملاحظات</label><textarea name="notes">{val('notes')}</textarea>
      <button class="btn p" style="width:100%;margin-top:16px">حفظ</button>
    </form>
  </div>
</div>
<div class="card" style="margin-top:16px">
  <h3>المحادثة</h3>
  <p class="mut" style="margin-top:6px">كلّم زكاي في التليجرام — نفس الحساب ونفس الذاكرة ونفس المهام.
  البيانات اللي حفظتها هنا هي اللي هيشتغل عليها.</p>
</div>
"""
    return page("لوحتي", body, NAV_IN)


def register(app) -> None:
    app.register_blueprint(site)

    app.add_url_rule("/welcome", "site_welcome", landing)

    @app.before_request
    def _site_home():
        if request.method == "GET" and request.path == "/" and request.args.get("chat") != "1":
            return landing()
