"""ZakAI site — signup, login, dashboard (Flask blueprint inside the same service).

Storage goes through the bot's KeyValue model in Turso:
  webuser:<email>      -> JSON {email, name, hash, salt, created}
  channel:web:<email>  -> JSON channel data

Default language is English; the nav has a toggle that switches to Arabic.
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

import site_plans

site = Blueprint("site", __name__)

LANGS = ("en", "ar")


# ---------- storage ----------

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


def _kv_del(key: str) -> bool:
    ai, loop = _ai()
    if not ai or not loop:
        return False
    import asyncio  # noqa: PLC0415

    async def _drop() -> bool:
        row = await ai.KeyValue.get(key=key)
        if row is None:
            return False
        await row.delete_row()
        return True

    try:
        return bool(asyncio.run_coroutine_threadsafe(_drop(), loop).result(timeout=15))
    except Exception:  # noqa: BLE001
        return False


def _hash(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()


# ---------- language ----------

TEXTS = {
    "en": {
        "brand_tag": "one place for your accounts",
        "signin": "Sign in",
        "signup": "Create account",
        "dashboard": "My account",
        "logout": "Sign out",
        "home_title": "All your accounts and channels in <span>one place</span>",
        "home_lead": "Sign up, add your channel details, and talk to ZakAI — it prepares the content, "
                     "publishes it and sends you the link. No passwords in chat, everything stored safely.",
        "start_free": "Start free",
        "have_account": "I have an account",
        "card1_t": "Your accounts, organised",
        "card1_b": "YouTube, Facebook, TikTok and any other platform — every account and its permission "
                   "in one place.",
        "card2_t": "One assistant",
        "card2_b": "ZakAI writes the script, makes the video and publishes it — then sends you the link "
                   "on Telegram.",
        "signup_t": "Create account",
        "signup_sub": "Open to everyone — no invitation needed.",
        "name": "Name",
        "email": "Email",
        "password": "Password",
        "password_ph": "At least 6 characters",
        "signup_btn": "Create my account",
        "already": "Already have an account?",
        "login_t": "Sign in",
        "login_btn": "Sign in",
        "no_account": "No account yet?",
        "welcome": "Welcome",
        "dash_sub": "Manage your channels and accounts from here.",
        "saved": "Saved",
        "accounts": "Accounts",
        "youtube": "YouTube",
        "facebook": "Facebook",
        "tiktok": "TikTok",
        "page": "Page",
        "account": "Account",
        "connected": "Connected",
        "needs_data": "Needs details",
        "needs_perm": "Needs permission",
        "no_passwords": "No passwords or tokens are shown here — status only.",
        "channel_data": "Channel details",
        "channel_name": "Channel name",
        "channel_url": "Channel link",
        "niche": "Content type",
        "country": "Country",
        "notes": "Notes",
        "save": "Save",
        "chat_card_t": "Chat",
        "chat_card_b": "Talk to ZakAI on Telegram — same account, same memory, same jobs. "
                       "The details you save here are what it works on.",
        "err_email": "Enter a valid email.",
        "err_password": "Password must be at least 6 characters.",
        "err_exists": "That email is already registered — sign in instead.",
        "err_save": "Could not save, try again.",
        "err_login": "Wrong email or password.",
        "egypt": "Egypt",
        "not_set": "not set yet",
        "switch": "العربية",
        "lang_next": "ar",
        "dir": "ltr",
        "plan_card": "Plan",
        "plan_free": "Free forever",
        "plan_extra": "Paid extras",
        "usage": "Channels",
        "per_platform_limit": "per platform",
        "add_channel": "Add a channel",
        "platform": "Platform",
        "channel_added": "Channel added",
        "channel_removed": "Channel removed",
        "limit_hit": "You reached the free limit for this platform.",
        "upgrade_cta": "Request more channels",
        "upgrade_sent": "Request sent. We will activate it after payment confirmation.",
        "payments_off": "Payments are not enabled yet.",
        "active_until": "Active until",
        "remove": "Remove",
        "slot": "Daily slot",
        "type_islamic": "Islamic stories",
        "type_athkar": "Remembrance (athkar)",
        "type_quran": "Quran recitation",
        "type_football": "Football",
        "type_horror": "Egyptian horror",
        "type_manners": "Good manners",
        "type_animals": "Kindness to animals",
    },
    "ar": {
        "brand_tag": "كل حساباتك في مكان واحد",
        "signin": "دخول",
        "signup": "أنشئ حساب",
        "dashboard": "لوحتي",
        "logout": "خروج",
        "home_title": "كل حساباتك وقنواتك في <span>مكان واحد</span>",
        "home_lead": "سجّل، حط بيانات قناتك، وكلّم زكاي — هو بيجهّز المحتوى وينشر ويرجّعلك اللينك. "
                     "مفيش باسوردات في الشات، وكل حاجة متخزنة بأمان.",
        "start_free": "ابدأ مجانًا",
        "have_account": "عندي حساب",
        "card1_t": "حساباتك منظمة",
        "card1_b": "يوتيوب، فيسبوك، تيك توك وأي سوشيال — حالة كل حساب وإذنه في مكان واحد.",
        "card2_t": "مساعد واحد",
        "card2_b": "زكاي بيكتب السكربت، يعمل الفيديو، وينشر — ويرجّعلك اللينك في التليجرام.",
        "signup_t": "إنشاء حساب",
        "signup_sub": "مفتوح للجميع — من غير دعوة.",
        "name": "الاسم",
        "email": "الإيميل",
        "password": "الباسورد",
        "password_ph": "٦ حروف على الأقل",
        "signup_btn": "إنشاء الحساب",
        "already": "عندك حساب؟",
        "login_t": "دخول",
        "login_btn": "دخول",
        "no_account": "مفيش حساب؟",
        "welcome": "أهلاً",
        "dash_sub": "من هنا تدير قناتك وحساباتك.",
        "saved": "البيانات اتحفظت",
        "accounts": "الحسابات",
        "youtube": "يوتيوب",
        "facebook": "فيسبوك",
        "tiktok": "تيك توك",
        "page": "صفحة",
        "account": "حساب",
        "connected": "متصل",
        "needs_data": "محتاج بيانات",
        "needs_perm": "محتاج إذن",
        "no_passwords": "مفيش أي باسورد أو توكن معروض هنا — حالة بس.",
        "channel_data": "بيانات القناة",
        "channel_name": "اسم القناة",
        "channel_url": "لينك القناة",
        "niche": "نوع المحتوى",
        "country": "البلد",
        "notes": "ملاحظات",
        "save": "حفظ",
        "chat_card_t": "المحادثة",
        "chat_card_b": "كلّم زكاي في التليجرام — نفس الحساب ونفس الذاكرة ونفس المهام. "
                       "البيانات اللي حفظتها هنا هي اللي هيشتغل عليها.",
        "err_email": "اكتب إيميل صح.",
        "err_password": "الباسورد لازم ٦ حروف على الأقل.",
        "err_exists": "الإيميل ده متسجل قبل كده — ادخل من صفحة الدخول.",
        "err_save": "حصلت مشكلة في الحفظ، جرّب تاني.",
        "err_login": "الإيميل أو الباسورد غلط.",
        "egypt": "مصر",
        "not_set": "لسه مش متحددة",
        "switch": "English",
        "lang_next": "en",
        "dir": "rtl",
        "plan_card": "الباقة",
        "plan_free": "مجاني للأبد",
        "plan_extra": "قنوات زيادة",
        "usage": "القنوات",
        "per_platform_limit": "لكل منصة",
        "add_channel": "أضف قناة",
        "platform": "المنصة",
        "channel_added": "القناة اتضافت",
        "channel_removed": "القناة اتشالت",
        "limit_hit": "وصلت لحد القنوات المجاني على المنصة دي.",
        "upgrade_cta": "اطلب قنوات زيادة",
        "upgrade_sent": "الطلب اتبعت. هنفعّله بعد تأكيد الدفع.",
        "payments_off": "الدفع لسه مش مفعّل.",
        "active_until": "شغال لحد",
        "remove": "شيل",
        "slot": "ميعاد النشر اليومي",
        "type_islamic": "قصص دينية",
        "type_athkar": "أذكار",
        "type_quran": "تلاوة وخشوع",
        "type_football": "كورة",
        "type_horror": "رعب مصري",
        "type_manners": "حسن التعامل",
        "type_animals": "الطيبة مع الحيوانات",
    },
}


def lang() -> str:
    """اختيار المستخدم يغلب، وبعده لغة جهازه، وإلا إنجليزي."""
    arg = request.args.get("lang")
    if arg in LANGS:
        session["lang"] = arg
        return arg
    code = session.get("lang")
    if code in LANGS:
        return code
    accept = (request.headers.get("Accept-Language") or "").lower()
    for part in accept.split(","):
        tag = part.split(";")[0].strip()
        if tag.startswith("ar"):
            return "ar"
        if tag.startswith("en"):
            return "en"
    return "en"


def t(key: str) -> str:
    return TEXTS[lang()].get(key, key)


# ---------- layout ----------

BASE_CSS = """
:root{--bg:#08090d;--panel:#11141c;--panel2:#151926;--line:#232838;--txt:#eef1f7;--mut:#8b93a7;
--acc:#6d5efc;--acc2:#22d3ee;--ok:#31d0aa;--warn:#f7b955}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--txt);font-family:"Segoe UI",Tahoma,system-ui,sans-serif;
background-image:radial-gradient(900px 500px at 85% -10%,rgba(109,94,252,.20),transparent 60%),
radial-gradient(700px 400px at 5% 5%,rgba(34,211,238,.10),transparent 60%);min-height:100vh}
a{color:inherit;text-decoration:none}
.wrap{max-width:1080px;margin:0 auto;padding:26px 20px 70px}
nav{display:flex;justify-content:space-between;align-items:center;padding:8px 0 26px;gap:12px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:19px}
.logo{width:32px;height:32px;border-radius:10px;background:linear-gradient(135deg,var(--acc),var(--acc2))}
.btn{border:0;border-radius:12px;padding:12px 20px;font-size:15px;font-weight:700;cursor:pointer;
font-family:inherit;display:inline-block}
.btn.p{background:linear-gradient(135deg,var(--acc),#8b7bff);color:#fff;box-shadow:0 10px 26px rgba(109,94,252,.32)}
.btn.g{background:transparent;color:var(--txt);border:1px solid var(--line)}
.btn.s{padding:8px 14px;font-size:13px}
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
.pill{font-size:12px;padding:4px 10px;border-radius:999px;border:1px solid;white-space:nowrap}
.pill.ok{color:var(--ok);border-color:rgba(49,208,170,.35);background:rgba(49,208,170,.08)}
.pill.warn{color:var(--warn);border-color:rgba(247,185,85,.35);background:rgba(247,185,85,.08)}
.mut{color:var(--mut);font-size:13px}
.err{background:rgba(255,107,107,.1);border:1px solid rgba(255,107,107,.35);color:#ff9b9b;
border-radius:12px;padding:12px 14px;margin-top:14px;font-size:14px}
.ok{background:rgba(49,208,170,.1);border:1px solid rgba(49,208,170,.35);color:var(--ok);
border-radius:12px;padding:12px 14px;margin-top:14px;font-size:14px}
@media(max-width:760px){.grid{grid-template-columns:1fr}h1{font-size:32px}}
"""

LAYOUT = """<!doctype html><html lang="__LANG__" dir="__DIR__"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>__TITLE__ — ZakAI</title>
<style>__CSS__</style></head><body><div class="wrap">
<nav><a class="brand" href="/"><span class="logo"></span> ZakAI</a>
<div style="display:flex;gap:10px;align-items:center">__NAV__</div></nav>
__BODY__
</div></body></html>"""


def page(title: str, body: str, nav: str = "") -> str:
    code = lang()
    return (LAYOUT.replace("__TITLE__", title).replace("__CSS__", BASE_CSS)
            .replace("__NAV__", nav).replace("__BODY__", body)
            .replace("__LANG__", code).replace("__DIR__", TEXTS[code]["dir"]))


def lang_button() -> str:
    return (f'<a class="btn g s" href="?lang={t("lang_next")}">{t("switch")}</a>')


def nav_out() -> str:
    return (lang_button()
            + f'<a class="btn g" href="/login">{t("signin")}</a>'
            + f'<a class="btn p" href="/signup">{t("signup")}</a>')


def nav_in() -> str:
    return (lang_button()
            + f'<a class="btn g" href="/app">{t("dashboard")}</a>'
            + f'<a class="btn g" href="/logout">{t("logout")}</a>')


# ---------- pages ----------

@site.get("/")
def landing():
    body = f"""
<h1>{t("home_title")}</h1>
<p class="lead">{t("home_lead")}</p>
<div style="display:flex;gap:12px;margin-top:22px;flex-wrap:wrap">
  <a class="btn p" href="/signup">{t("start_free")}</a>
  <a class="btn g" href="/login">{t("have_account")}</a>
</div>
<div class="grid" style="margin-top:34px">
  <div class="card"><h3 style="margin-bottom:8px">{t("card1_t")}</h3>
    <p class="mut">{t("card1_b")}</p></div>
  <div class="card"><h3 style="margin-bottom:8px">{t("card2_t")}</h3>
    <p class="mut">{t("card2_b")}</p></div>
</div>
"""
    nav = nav_in() if session.get("site_user") else nav_out()
    return page("Home" if lang() == "en" else "الرئيسية", body, nav)


@site.route("/signup", methods=["GET", "POST"])
def signup():
    error = ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        name = (request.form.get("name") or "").strip()[:60]
        password = request.form.get("password") or ""
        if "@" not in email or len(email) < 6:
            error = t("err_email")
        elif len(password) < 6:
            error = t("err_password")
        elif _kv_get(f"webuser:{email}"):
            error = t("err_exists")
        else:
            salt = secrets.token_hex(8)
            record = {"email": email, "name": name or email.split("@")[0],
                      "salt": salt, "hash": _hash(password, salt), "created": int(time.time())}
            if not _kv_put(f"webuser:{email}", record):
                error = t("err_save")
            else:
                session["site_user"] = email
                return redirect(url_for("site.dashboard"))
    body = f"""
<div class="card" style="max-width:520px;margin:20px auto">
  <h2>{t("signup_t")}</h2>
  <p class="mut" style="margin-top:6px">{t("signup_sub")}</p>
  {f'<div class="err">{error}</div>' if error else ''}
  <form method="post">
    <label>{t("name")}</label><input name="name">
    <label>{t("email")}</label><input name="email" type="email" required placeholder="name@example.com">
    <label>{t("password")}</label><input name="password" type="password" required placeholder="{t("password_ph")}">
    <button class="btn p" style="width:100%;margin-top:20px">{t("signup_btn")}</button>
  </form>
  <p class="mut" style="margin-top:14px">{t("already")} <a href="/login" style="color:var(--acc2)">{t("signin")}</a></p>
</div>
"""
    return page(t("signup_t"), body, nav_out())


@site.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        record = _kv_get(f"webuser:{email}")
        if not record or not hmac.compare_digest(record.get("hash", ""), _hash(password, record.get("salt", ""))):
            error = t("err_login")
        else:
            session["site_user"] = email
            return redirect(url_for("site.dashboard"))
    body = f"""
<div class="card" style="max-width:520px;margin:20px auto">
  <h2>{t("login_t")}</h2>
  {f'<div class="err">{error}</div>' if error else ''}
  <form method="post">
    <label>{t("email")}</label><input name="email" type="email" required>
    <label>{t("password")}</label><input name="password" type="password" required>
    <button class="btn p" style="width:100%;margin-top:20px">{t("login_btn")}</button>
  </form>
  <p class="mut" style="margin-top:14px">{t("no_account")} <a href="/signup" style="color:var(--acc2)">{t("signup")}</a></p>
</div>
"""
    return page(t("login_t"), body, nav_out())


@site.get("/logout")
def logout():
    session.pop("site_user", None)
    return redirect(url_for("site.landing"))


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
    name = record.get("name", email)

    info = site_plans.limits(email)
    items = site_plans.channels_get(email)
    counts = site_plans.usage(items)
    sub = info["sub"]
    plan_label = t("plan_extra") if sub["active"] else t("plan_free")
    until = (time.strftime("%Y-%m-%d", time.localtime(sub["active_until"]))
             if sub["active"] else "")
    usage_rows = ""
    for platform in site_plans.PLATFORMS:
        usage_rows += (
            f'<div class="row"><div>{t(platform)}</div>'
            f'<span class="pill {"ok" if counts[platform] < info["per_platform"] else "warn"}">'
            f'{counts[platform]} / {info["per_platform"]}</span></div>')
    channel_rows = ""
    for item in items:
        channel_rows += (
            f'<div class="row"><div>{t(item.get("platform", "youtube"))}'
            f'<div class="mut">{(item.get("name") or "")[:60]} · {t("slot")}: '
            f'{int(item.get("slot_hour", 0)):02d}:00</div></div>'
            f'<form method="post" action="/channels/remove">'
            f'<input type="hidden" name="cid" value="{item.get("id", "")}">'
            f'<button class="btn g s">{t("remove")}</button></form></div>')
    if not channel_rows:
        channel_rows = f'<p class="mut">{t("not_set")}</p>'
    plan_options = ""
    for plan in info["cfg"]["extra_plans"]:
        label = plan.get("label_ar") if lang() == "ar" else plan.get("label_en")
        plan_options += (f'<option value="{plan.get("id")}">{label} — '
                         f'{plan.get("price_egp")} EGP</option>')
    plans_html = f"""
<div class="grid" style="margin-top:16px">
  <div class="card">
    <h3 style="margin-bottom:10px">{t("plan_card")}</h3>
    <div class="row"><div>{plan_label}
      <div class="mut">{info["per_platform"]} {t("per_platform_limit")}</div></div>
      <span class="pill ok">{counts["total"]} / {info["max_total"]}</span></div>
    {f'<p class="mut">{t("active_until")} {until}</p>' if until else ''}
    <h4 style="margin:14px 0 8px">{t("usage")}</h4>
    {usage_rows}
    <p class="mut" style="margin-top:10px">{t("payments_off")}</p>
    <form method="post" action="/upgrade" style="margin-top:10px">
      <label>{t("upgrade_cta")}</label>
      <select name="plan">{plan_options}</select>
      <button class="btn p" style="width:100%;margin-top:12px">{t("upgrade_cta")}</button>
    </form>
  </div>
  <div class="card">
    <h3 style="margin-bottom:10px">{t("add_channel")}</h3>
    {channel_rows}
    <form method="post" action="/channels/add">
      <label>{t("platform")}</label>
      <select name="platform">
        <option value="youtube">{t("youtube")}</option>
        <option value="facebook">{t("facebook")}</option>
        <option value="tiktok">{t("tiktok")}</option>
      </select>
      <label>{t("channel_name")}</label><input name="name" required>
      <label>{t("channel_url")}</label><input name="url" placeholder="https://...">
      <label>{t("niche")}</label>
      <select name="content_type">
        <option value="islamic">{t("type_islamic")}</option>
        <option value="athkar">{t("type_athkar")}</option>
        <option value="quran">{t("type_quran")}</option>
        <option value="football">{t("type_football")}</option>
        <option value="horror">{t("type_horror")}</option>
        <option value="manners">{t("type_manners")}</option>
        <option value="animals">{t("type_animals")}</option>
      </select>
      <button class="btn p" style="width:100%;margin-top:12px">{t("add_channel")}</button>
    </form>
  </div>
</div>
"""
    notice = ""
    if request.args.get("added"):
        notice = f'<div class="ok">{t("channel_added")} ✅</div>'
    elif request.args.get("removed"):
        notice = f'<div class="ok">{t("channel_removed")} ✅</div>'
    elif request.args.get("limit"):
        notice = f'<div class="err">{t("limit_hit")}</div>'
    elif request.args.get("upgraded"):
        notice = f'<div class="ok">{t("upgrade_sent")}</div>' 
    body = f"""
<h2>{t("welcome")} {name}</h2>
<p class="mut" style="margin-top:6px">{t("dash_sub")}</p>
{f'<div class="ok">{t("saved")} ✅</div>' if saved else ''}
{notice}
<div class="grid" style="margin-top:22px">
  <div class="card">
    <h3 style="margin-bottom:10px">{t("accounts")}</h3>
    <div class="row"><div>{t("youtube")}<div class="mut">{t("channel_name")}: {val('channel_name') or t('not_set')}</div></div>
      <span class="pill {'ok' if val('channel_url') else 'warn'}">{t('connected') if val('channel_url') else t('needs_data')}</span></div>
    <div class="row"><div>{t("facebook")}<div class="mut">{t("page")}</div></div><span class="pill warn">{t("needs_perm")}</span></div>
    <div class="row"><div>{t("tiktok")}<div class="mut">{t("account")}</div></div><span class="pill warn">{t("needs_perm")}</span></div>
    <p class="mut" style="margin-top:10px">{t("no_passwords")}</p>
  </div>
  <div class="card">
    <h3 style="margin-bottom:10px">{t("channel_data")}</h3>
    <form method="post">
      <label>{t("channel_name")}</label><input name="channel_name" value="{val('channel_name')}" required>
      <label>{t("channel_url")}</label><input name="channel_url" value="{val('channel_url')}" placeholder="https://youtube.com/@...">
      <label>{t("niche")}</label><input name="niche" value="{val('niche')}">
      <label>{t("country")}</label><input name="country" value="{val('country') or t('egypt')}">
      <label>{t("notes")}</label><textarea name="notes">{val('notes')}</textarea>
      <button class="btn p" style="width:100%;margin-top:16px">{t("save")}</button>
    </form>
  </div>
</div>
{plans_html}
<div class="card" style="margin-top:16px">
  <h3>{t("chat_card_t")}</h3>
  <p class="mut" style="margin-top:6px">{t("chat_card_b")}</p>
</div>
"""
    return page(t("dashboard"), body, nav_in())


@site.post("/channels/add")
def channels_add():
    email = session.get("site_user")
    if not email:
        return redirect(url_for("site.login"))
    platform = (request.form.get("platform") or "").strip().lower()
    name = (request.form.get("name") or "").strip()
    url = (request.form.get("url") or "").strip()
    content_type = (request.form.get("content_type") or "islamic").strip().lower()
    ok, _reason = site_plans.add_channel(email, platform, name, url, content_type)
    return redirect("/app?" + ("added=1" if ok else "limit=1"))


@site.post("/channels/remove")
def channels_remove():
    email = session.get("site_user")
    if not email:
        return redirect(url_for("site.login"))
    site_plans.remove_channel(email, (request.form.get("cid") or "").strip())
    return redirect("/app?removed=1")


@site.post("/upgrade")
def upgrade():
    email = session.get("site_user")
    if not email:
        return redirect(url_for("site.login"))
    site_plans.request_upgrade(email, (request.form.get("plan") or "").strip())
    return redirect("/app?upgraded=1")


@site.get("/admin/activate")
def admin_activate():
    setup = os.environ.get("SETUP_KEY", "").strip()
    if not setup or request.args.get("key") != setup:
        abort(403)
    email = (request.args.get("email") or "").strip().lower()
    plan_id = (request.args.get("plan") or "extra3").strip()
    days = int(request.args.get("days") or 30)
    if not email:
        return "missing email", 400
    rec = site_plans.sub_set(email, plan_id, days)
    return f"activated {email}: {rec}", 200


@site.get("/admin/deactivate")
def admin_deactivate():
    setup = os.environ.get("SETUP_KEY", "").strip()
    if not setup or request.args.get("key") != setup:
        abort(403)
    email = (request.args.get("email") or "").strip().lower()
    if not email:
        return "missing email", 400
    site_plans.sub_clear(email)
    return f"deactivated {email}", 200


@site.get("/admin/del")
def admin_del():
    """Admin cleanup: /admin/del?key=<SETUP_KEY>&k=<key> removes one key_values row."""
    setup = os.environ.get("SETUP_KEY", "").strip()
    if not setup or request.args.get("key") != setup:
        abort(403)
    key = (request.args.get("k") or "").strip()
    if not key:
        return "missing k", 400
    ok = _kv_del(key)
    return f"{'deleted' if ok else 'not found'}: {key}", 200


def register(app) -> None:
    app.register_blueprint(site)
    try:
        import points_http  # noqa: PLC0415
        points_http.register(app)
    except Exception:  # noqa: BLE001
        pass

    app.add_url_rule("/welcome", "site_welcome", landing)

    @app.before_request
    def _site_home():
        if request.method == "GET" and request.path == "/" and request.args.get("chat") != "1":
            return landing()
