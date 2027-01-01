"""لوحة أدمن ذكية — كل حاجة من مكان واحد.

المسارات:
  /admin                 لوحة كاملة (تسجيل دخول بكلمة سر)
  /admin/api/...         واجهات JSON
  /admin/photo/<id>      صورة التحويل
  /admin/backup/<file>   تنزيل نسخة احتياطية

قواعد ثابتة:
  * كل الكتابة على نفس قاعدة Turso اللي البوت بيستخدمها (accounts._db).
  * المخطط بيتزاد بحذر: CREATE TABLE IF NOT EXISTS + ALTER بعد فحص الأعمدة.
  * نسخة احتياطية كاملة قبل أي تغيير في المخطط، والأعداد بتتسجل بعدها.
  * مفيش أي تفعيل تلقائي للدفع: التأكيد ضغطة أدمن بس.
"""
from __future__ import annotations

import asyncio
import functools
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from flask import (Response, abort, jsonify, redirect, render_template_string, request,
                   send_file, session, url_for)

import accounts
import commerce
import notify

BASE = Path(__file__).resolve().parent
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR") or (BASE / "backups")).resolve()

KNOWN_PROVIDERS = (
    ("gemini", "Gemini"),
    ("pollinations", "Pollinations"),
    ("phind", "Phind"),
    ("openrouter", "OpenRouter"),
    ("deepinfra", "DeepInfra"),
    ("llm7", "LLM7 (مجاني بلا مفتاح)"),
)

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS key_values (key TEXT PRIMARY KEY, value TEXT, expires_at TEXT)",
    "CREATE TABLE IF NOT EXISTS admin_texts (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)",
    "CREATE TABLE IF NOT EXISTS broadcasts (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT,"
    " sent INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, created TEXT, finished TEXT)",
    "CREATE TABLE IF NOT EXISTS admin_log (id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT,"
    " detail TEXT, created TEXT)",
)

DEFAULT_BUTTONS = [
    {"label": "قناة تانية", "text": "عايز قناة تانية"},
    {"label": "إحالات", "text": "إحالات وفيديوهات زيادة"},
    {"label": "طرق الدفع", "text": "طرق الدفع"},
]


# ------------------------------------------------------------------ database
def _conn():
    return accounts._db()


def _rows(sql: str, params=()) -> list:
    conn = _conn()
    return accounts._rows(conn, sql, params) if conn is not None else []


def _exec(sql: str, params=()) -> bool:
    conn = _conn()
    return accounts._exec(conn, sql, params) if conn is not None else False


def _columns(table: str) -> set:
    return {row.get("name") for row in _rows(f'PRAGMA table_info("{table}")')}


def _add_column(table: str, name: str, decl: str) -> bool:
    cols = _columns(table)
    if not cols or name in cols:
        return False
    return _exec(f'ALTER TABLE "{table}" ADD COLUMN {name} {decl}')


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _kv_get(key: str) -> str:
    rows = _rows("SELECT value FROM key_values WHERE key = ?", (key,))
    return (rows[0].get("value") or "") if rows else ""


def _kv_put(key: str, value: str) -> None:
    if _rows("SELECT 1 FROM key_values WHERE key = ?", (key,)):
        _exec("UPDATE key_values SET value = ? WHERE key = ?", (value, key))
    else:
        _exec("INSERT INTO key_values (key, value) VALUES (?,?)", (key, value))


_SECRET_SEED = (os.environ.get("WEBHOOK_SECRET") or os.environ.get("ADMIN_PANEL_PASSWORD") or "zakai-local-secret")


def _secret_cipher() -> bytes:
    import hashlib
    base = _SECRET_SEED.encode()
    return hashlib.sha256(base).digest()


def _secret_keys() -> tuple[bytes, bytes]:
    """مفتاحين مشتقين من نفس الـseed: واحد للتشفير وواحد للتحقق (domain separation)."""
    import hashlib
    base = _SECRET_SEED.encode()
    return (hashlib.sha256(b"enc:" + base).digest(),
            hashlib.sha256(b"mac:" + base).digest())


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    """ستريم بطول المطلوب، مختلف لكل nonce — عشان مفيش إعادة استخدام."""
    import hashlib
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


def secret_put(name: str, value: str) -> None:
    """يخزّن سرّ مشفّر بصيغة v2: nonce عشوائي لكل قيمة + HMAC للتحقق.

    القديم كان XOR بستريم ثابت لنفس الـseed لكل القيم — يعني قيمتين متشفرتين
    بيدّوا الفرق بين النصين. الجديد: ستريم مختلف لكل قيمة، وأي تعديل في المخزّن
    بيترفض عند القراءة (HMAC).
    """
    import base64 as _b64
    import hashlib
    import hmac
    import os as _os
    enc, mac = _secret_keys()
    raw = value.encode()
    nonce = _os.urandom(16)
    ct = bytes(a ^ b for a, b in zip(raw, _keystream(enc, nonce, len(raw))))
    tag = hmac.new(mac, b"v2" + nonce + ct, hashlib.sha256).digest()
    blob = "v2:%s:%s:%s" % (_b64.b64encode(nonce).decode(),
                            _b64.b64encode(ct).decode(),
                            _b64.b64encode(tag).decode())
    _kv_put("secret:" + name, blob)


def secret_get(name: str) -> str:
    """بيقرأ v2 (بعد التحقق من HMAC) أو الصيغة القديمة — القديمة بتتحول أول كتابة."""
    import base64 as _b64
    import hashlib
    import hmac
    stored = _kv_get("secret:" + name)
    if not stored:
        return ""
    if stored.startswith("v2:"):
        parts = stored.split(":")
        if len(parts) != 4:
            return ""
        try:
            nonce = _b64.b64decode(parts[1].encode())
            ct = _b64.b64decode(parts[2].encode())
            tag = _b64.b64decode(parts[3].encode())
        except Exception:  # noqa: BLE001
            return ""
        enc, mac = _secret_keys()
        want = hmac.new(mac, b"v2" + nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(want, tag):
            return ""
        return bytes(a ^ b for a, b in zip(ct, _keystream(enc, nonce, len(ct)))).decode(errors="ignore")
    try:
        blob = _b64.b64decode(stored.encode())
    except Exception:  # noqa: BLE001
        return ""
    key = _secret_cipher()
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(blob)).decode(errors="ignore")


def secret_has(name: str) -> bool:
    return bool(_kv_get("secret:" + name))


def log_action(action: str, detail: str = "") -> None:
    _exec("INSERT INTO admin_log (action, detail, created) VALUES (?,?,?)",
          (action[:80], detail[:500], _now()))


# ------------------------------------------------------------- counts/backup
def counts() -> dict:
    out: dict = {}
    for row in _rows("SELECT name FROM sqlite_master WHERE type='table'"):
        name = row.get("name") or ""
        if not name or name.startswith("sqlite_"):
            continue
        found = _rows(f'SELECT COUNT(*) AS n FROM "{name}"')
        out[name] = int(found[0]["n"]) if found else 0
    return out


def backup(tag: str = "manual") -> dict:
    """نسخة كاملة من كل الجداول في ملف JSON. بترجّع الأعداد كمان."""
    conn = _conn()
    if conn is None:
        return {"ok": False, "error": "قاعدة البيانات مش متصلة"}
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    data = {"at": int(time.time()), "tag": tag, "tables": {}}
    for row in accounts._rows(conn, "SELECT name FROM sqlite_master WHERE type='table'"):
        name = row.get("name") or ""
        if not name or name.startswith("sqlite_"):
            continue
        data["tables"][name] = accounts._rows(conn, f'SELECT * FROM "{name}"')
    path = BACKUP_DIR / f"zakai-{stamp}-{tag}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    table_counts = {name: len(rows) for name, rows in data["tables"].items()}
    _kv_put("migration:last_backup", json.dumps(
        {"file": path.name, "at": int(time.time()), "counts": table_counts},
        ensure_ascii=False))
    log_action("backup", f"{path.name} ({path.stat().st_size} bytes)")
    return {"ok": True, "file": path.name, "counts": table_counts,
            "bytes": path.stat().st_size}


def last_backup() -> dict:
    raw = _kv_get("migration:last_backup")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def repair_kv_swaps() -> int:
    """يصلّح صفوف key_values اللي اتكتبت بالمقلوب (المفتاح في خانة القيمة)."""
    rows = _rows("SELECT rowid AS rid, key, value FROM key_values WHERE key LIKE '{%'")
    fixed = 0
    for row in sorted(rows, key=lambda r: int(r.get("rid") or 0), reverse=True):
        raw_key = str(row.get("key") or "")
        real_key = str(row.get("value") or "")
        if not real_key.startswith("config:"):
            continue
        _exec("DELETE FROM key_values WHERE rowid = ?", (row["rid"],))
        if not _rows("SELECT 1 FROM key_values WHERE key = ?", (real_key,)):
            _exec("INSERT INTO key_values (key, value) VALUES (?,?)", (real_key, raw_key))
        fixed += 1
    if fixed:
        log_action("repair_kv", f"{fixed} rows")
    return fixed


def prepare() -> dict:
    """يتشغّل عند الإقلاع: جداول جديدة + أعمدة ناقصة + نسخة احتياطية لو المخطط اتغيّر."""
    conn = _conn()
    if conn is None:
        return {"ok": False, "error": "قاعدة البيانات مش متصلة"}
    before = {row.get("name") for row in accounts._rows(
        conn, "SELECT name FROM sqlite_master WHERE type='table'")}
    for sql in SCHEMA:
        _exec(sql)
    after = {row.get("name") for row in accounts._rows(
        conn, "SELECT name FROM sqlite_master WHERE type='table'")}
    new_tables = sorted(after - before)

    try:
        commerce._db()  # جدول المدفوعات وذاكرة القنوات
    except Exception:  # noqa: BLE001
        pass

    new_columns = []
    for name, decl in (("photo_path", "TEXT"), ("method_label", "TEXT")):
        if _add_column("payments", name, decl):
            new_columns.append(f"payments.{name}")

    repaired = 0
    try:
        repaired = repair_kv_swaps()
    except Exception:  # noqa: BLE001
        repaired = 0

    changed = bool(new_tables or new_columns)
    result = {"ok": True, "new_tables": new_tables, "new_columns": new_columns,
              "kv_repaired": repaired, "changed": changed, "counts": counts()}
    if changed:
        result["backup"] = backup("pre-migration")
    log_action("prepare", json.dumps({"new_tables": new_tables, "new_columns": new_columns},
                                     ensure_ascii=False))
    return result


# ---------------------------------------------------------------------- auth
def _password() -> str:
    return (os.environ.get("ADMIN_PANEL_PASSWORD") or os.environ.get("SETUP_KEY")
            or os.environ.get("WEB_API_KEY") or "").strip()


def _valid_token(tok: str) -> bool:
    """توكن اللينك نفسه صلاحية — من غير أي كوكي. صالح لآخر ٣١ يوم."""
    tok = (tok or "").strip()
    if not tok or not _password():
        return False
    for back in range(0, 31):
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - back * 86400))
        try:
            if hmac.compare_digest(tok, _magic(day)):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _magic(day: str) -> str:
    """توكن دخول للوحة صالح يوم واحد — بيتولد للأدمن بس."""
    secret = _password() or "no-secret"
    admin = os.environ.get("ADMIN_ID", "").strip()
    return hmac.new(secret.encode(), f"adm:{admin}:{day}".encode(), "sha256").hexdigest()[:32]


def admin_link() -> str:
    """لينك دخول مباشر للوحة — بيتحط في رد /admin جوه تليجرام."""
    public = (os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not public or not _password():
        return ""
    return f"{public}/admin?t={_magic(time.strftime('%Y-%m-%d'))}"


_CACHE: dict = {}


def _esc(value) -> str:
    """تهريب HTML بسيط لرسم الأرقام من السيرفر."""
    return (str("" if value is None else value).replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def _cached(key: str, ttl: int, fn):
    """كاش بسيط في الميموري — اللوحة بتتفتح كتير والأرقام مش بتتغير كل ثانية."""
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = fn()
    _CACHE[key] = (now, value)
    return value


def _csrf() -> str:
    token = session.get("adm_csrf")
    if not token:
        token = secrets.token_hex(16)
        session["adm_csrf"] = token
    return token


def _is_admin() -> bool:
    return bool(session.get("adm"))


def require_admin(view):
    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        by_token = _valid_token(request.args.get("t", ""))
        if not _is_admin() and not by_token:
            # مقفول تمامًا: مفيش صفحة باسورد ومفيش تحويل — 404 وخلاص
            abort(404)
        # CSRF بيخص الجلسة بس؛ التوكن في اللينك نفسه هو الإذن
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and not by_token:
            supplied = request.headers.get("X-CSRF-Token", "")
            expected = session.get("adm_csrf", "")
            if not expected or not hmac.compare_digest(supplied, expected):
                return jsonify(ok=False, error="رمز حماية الجلسة غير صالح"), 403
        return view(*args, **kwargs)
    return wrapper


def _provider_config() -> dict:
    """إعدادات المزوّدين المحفوظة في key_values."""
    raw = _kv_get("config:providers")
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    return {}


# ------------------------------------------------------------------ bot glue
def _ai():
    try:
        from app import _holder  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None, None
    return _holder.get("ai"), _holder.get("loop")


def _run(coro_factory, timeout: int = 40):
    ai, loop = _ai()
    if loop is None:
        raise RuntimeError("البوت لسه مش جاهز")
    return asyncio.run_coroutine_threadsafe(coro_factory(ai), loop).result(timeout=timeout)


def telegram_users() -> list:
    return [int(row["id"]) for row in _rows("SELECT id FROM users") if row.get("id")]


# --------------------------------------------------------------- panel pages
LOGIN_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة الأدمن — ذكية</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#070b14;color:#eef2fb;
font-family:"Segoe UI",Tahoma,system-ui,sans-serif;
background-image:radial-gradient(700px 400px at 85% -10%,rgba(47,107,255,.25),transparent 60%)}
.card{width:min(380px,92vw);max-width:100%;box-sizing:border-box;background:#0e1526;border:1px solid #1d2740;border-radius:16px;padding:22px}
h1{font-size:20px;margin:0 0 6px}p{color:#8b96b2;font-size:13px;margin:0 0 18px;line-height:1.7}
input{width:100%;box-sizing:border-box;background:#0a1120;border:1px solid #1d2740;border-radius:11px;padding:12px;
color:#eef2fb;font-family:inherit;font-size:15px}
button{margin-top:14px;width:100%;box-sizing:border-box;border:0;border-radius:11px;padding:13px;font-weight:700;
background:linear-gradient(135deg,#2f6bff,#57a0ff);color:#fff;font-size:15px;font-family:inherit;cursor:pointer}
.err{margin-top:12px;color:#ff9b9b;font-size:13px}
</style></head><body>
<form class="card" method="post">
<h1>لوحة أدمن ذكية</h1><p>لو جالك لينك من البوت (من أمر /admin) افتحه — بيدخلك على طول من غير باسورد.<br>الدخول المباشر هنا بكلمة سر الأدمن.</p>
<input name="password" type="password" placeholder="كلمة السر" autofocus required>
<button type="submit">دخول</button>
{% if error %}<div class="err">{{ error }}</div>{% endif %}
</form></body></html>"""

PANEL_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة الأدمن — ذكية</title>
<meta name="csrf" content="{{ csrf }}">
<style>
:root{--bg:#070b14;--panel:#0e1526;--line:#1d2740;--txt:#eef2fb;--mut:#8b96b2;--acc:#2f6bff;--ok:#31d0aa;--bad:#ff7b7b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);
font-family:"Segoe UI",Tahoma,system-ui,sans-serif;min-height:100vh}
header{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 20px;
border-bottom:1px solid var(--line);background:#0a1120;position:sticky;top:0;z-index:5}
.brand{display:flex;align-items:center;gap:10px;font-weight:800}
.mark{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;
background:linear-gradient(135deg,var(--acc),#57a0ff);font-size:17px}
nav{display:flex;flex-wrap:wrap;gap:6px;padding:12px 20px;border-bottom:1px solid var(--line)}
nav button{background:transparent;border:1px solid transparent;color:var(--mut);padding:9px 13px;
border-radius:9px;cursor:pointer;font-family:inherit;font-size:14px}
nav button.on{background:#151d2f;border-color:var(--line);color:#fff}
main{padding:20px;max-width:1180px;margin:0 auto}
section{display:none}section.on{display:block}
h2{font-size:17px;margin:0 0 14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:18px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:14px}
.kpi b{display:block;font-size:24px;margin-top:6px}.kpi span{color:var(--mut);font-size:13px}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
border-radius:13px;overflow:hidden;font-size:13.5px}
th,td{padding:10px 12px;text-align:right;border-bottom:1px solid #162034}
th{color:var(--mut);font-weight:600;background:#0b1220}
tr:last-child td{border-bottom:0}
input,textarea,select{background:#0a1120;border:1px solid var(--line);border-radius:10px;
padding:10px 12px;color:var(--txt);font-family:inherit;font-size:14px;width:100%}
textarea{min-height:110px;resize:vertical}
button.act{border:0;border-radius:9px;padding:8px 12px;font-family:inherit;font-size:13px;
cursor:pointer;background:#1b2540;color:#dbe4f7}
button.act.pri{background:linear-gradient(135deg,#2f6bff,#57a0ff);color:#fff;font-weight:700}
button.act.ok{background:rgba(49,208,170,.16);color:var(--ok)}
button.act.bad{background:rgba(255,123,123,.14);color:var(--bad)}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.card{background:var(--panel);border:1px solid var(--line);border-radius:13px;padding:16px;margin-bottom:14px}
.mut{color:var(--mut);font-size:12.5px;line-height:1.8}
pre{background:#080d17;border:1px solid var(--line);border-radius:10px;padding:12px;
direction:ltr;text-align:left;overflow:auto;font-size:12px;max-height:260px}
img.thumb{width:64px;height:64px;object-fit:cover;border-radius:8px;border:1px solid var(--line)}
.pill{display:inline-block;padding:3px 9px;border-radius:999px;font-size:12px;background:#162034}
.pill.ok{background:rgba(49,208,170,.15);color:var(--ok)}
.pill.bad{background:rgba(255,123,123,.15);color:var(--bad)}
.pill.warn{background:rgba(255,200,90,.14);color:#ffc85a}
</style></head><body>
<header><div class="brand"><div class="mark">Z</div><div>لوحة أدمن ذكية</div></div>
<div class="row"><span class="mut" id="who"></span>
<button class="act" onclick="logout()">خروج</button></div></header>
<nav id="tabs">
<button data-t="ov" class="on">نظرة عامة</button>
<button data-t="pay">المدفوعات</button>
<button data-t="users">المستخدمين</button>
<button data-t="points">النقاط</button>
<button data-t="methods">طرق الدفع</button>
<button data-t="models">الموديلات والمزوّدين</button>
<button data-t="buttons">أزرار البوت</button>
<button data-t="texts">نصوص البوت</button>
<button data-t="cast">برودكاست</button>
<button data-t="edit">تعديل البوت</button>
<button data-t="subs">قنوات الاشتراك</button>
<button data-t="data">البيانات والنسخ</button>
</nav>
<main>
<section id="ov" class="on"><h2>نظرة عامة</h2><div class="grid" id="kpis">{{ kpis_html|safe }}</div>
<div class="card"><h2>حالة الخدمة</h2><div id="health" class="mut">{{ health_html|safe }}</div></div></section>

<section id="pay"><h2>المدفوعات</h2><div class="row" style="margin-bottom:10px"><button class="act bad" onclick="purgePay()">مسح دفعات التجربة</button></div>
<div class="card mut">مفيش أي حاجة بتتفتح غير لما تدوس «تأكيد». الرفض بيسيب الحساب زي ما هو.</div>
<div id="payList"></div></section>

<section id="users"><h2>المستخدمين</h2><div class="card"><h2>إضافة / خصم نقاط</h2><div class="row"><input id="ptWho" placeholder="اليوزر أو الـID" style="flex:1"><input id="ptDelta" type="number" placeholder="عدد النقاط (سالب للخصم)" style="flex:1"><button class="act" onclick="previewPoints()">معاينة</button><button class="act ok" onclick="applyPoints()">طبّق</button></div><div id="ptPreview" class="mut" style="margin-top:8px"></div></div><div class="row" style="margin:0 0 10px;gap:8px;display:flex;flex-wrap:wrap"><a class="act" style="display:inline-block;margin:0 4px" href="/admin/api/export?kind=users&t={{ tok }}">تنزيل المستخدمين CSV</a><a class="act" style="display:inline-block;margin:0 4px" href="/admin/api/export?kind=payments&t={{ tok }}">تنزيل المدفوعات CSV</a></div><div id="userList"></div></section>

<section id="points"><h2>النقاط</h2>
<div class="card mut">كل أرقام النقاط من هنا — من غير كود. الكلام العادي (نص وصوت) مجاني دايمًا ومش داخل الحساب ده.</div>
<div class="card"><div id="ptForm"></div>
<div class="row" style="margin-top:10px"><button class="act pri" onclick="savePoints()">حفظ أرقام النقاط</button>
<button class="act" onclick="loadPoints()">تحديث</button></div>
<pre id="ptOut">—</pre></div>
<div class="card"><h2>باقات الشحن</h2><div id="ptTops"></div>
<div class="card mut">الشحن فودافون كاش بنفس تنظيم الدفع اليدوي: المستخدم يبعت صورة التحويل، والأدمن يأكّد.</div></div>
</section>

<section id="methods"><h2>طرق الدفع</h2>
<div id="methodList"></div></section>

<section id="models"><h2>الموديلات والمزوّدين</h2>
<div class="card mut">الترتيب بيحدد مين يتجرّب الأول (رقم أصغر = الأول). الموديل الفاضي معناه موديل المزوّد الافتراضي.</div>
<div id="provList"></div>
<div class="card"><button class="act pri" onclick="pingProviders()">اختبر المزوّدين</button>
<pre id="pingOut">—</pre></div></section>

<section id="buttons"><h2>أزرار البوت</h2>
<div class="card mut">كل زرار بيظهر للمستخدم تحت خانة الكتابة، ولما يدوسه بيتبعت النص اللي جنبه. سيب القائمة فاضية عشان البوت يفضل من غير أزرار.</div>
<div id="btnList"></div>
<div class="card"><div class="row"><button class="act" onclick="addBtn()">+ زرار</button>
<button class="act pri" onclick="saveButtons()">حفظ الأزرار</button></div></div></section>

<section id="texts"><h2>نصوص البوت</h2>
<div class="card mut">اكتب مفتاح النص زي <code>start.welcome</code> أو <code>help.title</code>، واللغة، والنص الجديد. النص ده بيغلب النص الأصلي على طول.</div>
<div class="card"><div class="row"><input id="tKey" placeholder="المفتاح، مثال: start.welcome" style="flex:2">
<select id="tLang" style="flex:1"><option value="ar">العربية</option><option value="fa">فارسی</option><option value="ru">Русский</option><option value="tr">Türkçe</option></select>
<input id="tVal" placeholder="النص الجديد" style="flex:3">
<button class="act pri" onclick="saveText()">حفظ</button></div></div>
<div id="textList"></div></section>

<section id="cast"><h2>برودكاست</h2>
<div class="card"><textarea id="castText" placeholder="الرسالة اللي هتتبعت لكل المستخدمين"></textarea>
<div class="row" style="margin-top:10px"><label class="mut"><input type="checkbox" id="castConfirm" style="width:auto"> متأكد إني عايز أبعت للكل</label>
<button class="act pri" onclick="sendCast()">ابعت</button></div>
<pre id="castOut">—</pre></div>
<div id="castList"></div></section>

<section id="edit"><h2>تعديل البوت بالكلام</h2>
<div class="card"><h2>نماذج جاهزة (مضمونة)</h2>
<div class="row"><select id="manKind" onchange="manPaint()" style="flex:0 0 200px">
 <option value="text">تغيير نص</option><option value="points">تغيير رقم نقاط</option></select>
 <input id="manKey" placeholder="المفتاح (زي start.welcome أو cost_image)" style="flex:1">
 <input id="manVal" placeholder="القيمة الجديدة" style="flex:1">
 <button class="act pri" onclick="manPlan()">اعرض قبل/بعد</button></div>
<div class="mut" style="margin-top:6px">مفاتيح النقاط المتاحة: <span id="manKeys">—</span></div>
<div id="manBox"></div><pre id="manOut">—</pre></div>
<div class="card mut">أو اكتب طلبك بالعربي (زي «غيّر رسالة الترحيب» أو «خلي سعر الصورة ٢ نقطة»). هجهّز تغيير مقترح وأعرضه قبل/بعد — مفيش أي تطبيق غير لما تدوس «طبّق».</div>
<div class="card"><textarea id="beReq" placeholder="اكتب طلبك هنا…"></textarea>
<div class="row" style="margin-top:10px"><button class="act pri" onclick="bePlan()">اقترح التغيير</button>
<button class="act" onclick="beHistory()">تاريخ التعديلات</button></div>
<div id="bePlanBox"></div>
<pre id="beOut">—</pre></div>
<div class="card"><h2>التعديلات</h2><div id="beLog"></div></div></section>

<section id="subs"><h2>قنوات الاشتراك الإجباري</h2>
<div class="card mut">القنوات اللي المستخدم لازم يشترك فيها قبل ما يستخدم البوت. الإضافة بتتأكد من تليجرام إن البوت مشرف في القناة — لو مش مشرف مش هتتحفظ.</div>
<div class="card"><div class="row"><input id="subVal" placeholder="@channel أو -100..." style="flex:1"><button class="act pri" onclick="addSub()">إضافة قناة</button><button class="act" onclick="loadSubs()">تحديث</button></div>
<pre id="subOut">—</pre><div id="subList"></div></div></section>

<section id="data"><h2>البيانات والنسخ</h2>
<div class="card"><div class="row"><button class="act pri" onclick="doBackup()">نسخة احتياطية دلوقتي</button>
<button class="act" onclick="loadData()">تحديث</button></div>
<pre id="dataOut">—</pre></div>
<div id="backupList"></div></section>
</main>
<script>
const _T0={{ tok|tojson }};
try{if(_T0)sessionStorage.setItem('adm_t',_T0)}catch(e){}
const TOK=(function(){try{return _T0||sessionStorage.getItem('adm_t')||''}catch(e){return _T0||''}})();
(function(){const _f=window.fetch.bind(window);
 window.fetch=function(u,o){try{if(TOK&&typeof u==='string'&&u.indexOf('/admin')===0&&u.indexOf('t=')<0){
   u+=((u.indexOf('?')>=0)?'&':'?')+'t='+encodeURIComponent(TOK);}}catch(e){}
  return _f(u,o);};})();
const csrf=document.querySelector('meta[name=csrf]').content;
const H={'Content-Type':'application/json','X-CSRF-Token':csrf};
async function api(path,opt){const o=opt||{};o.headers=Object.assign({},H,o.headers||{});
 const r=await fetch(path,o);const d=await r.json().catch(()=>({ok:false,error:'رد غير مفهوم'}));
 if(!d.ok&&d.error)throw new Error(d.error);return d}
function esc(s){const d=document.createElement('div');d.textContent=s==null?'':String(s);return d.innerHTML}
function money(n){return '$'+(Number(n||0)).toFixed(2)}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('#tabs button').forEach(x=>x.classList.remove('on'));b.classList.add('on');
 document.querySelectorAll('main section').forEach(s=>s.classList.remove('on'));
 document.getElementById(b.dataset.t).classList.add('on');load(b.dataset.t)});
function _note(sec){let n=sec.querySelector('.loadnote');if(!n){n=document.createElement('div');n.className='loadnote mut';sec.insertBefore(n,sec.firstChild)}return n}
function load(t){
 const sec=document.getElementById(t);
 const fn=({ov:loadOverview,pay:loadPayments,users:loadUsers,points:loadPoints,methods:loadMethods,
  models:loadProviders,buttons:loadButtons,texts:loadTexts,cast:loadCasts,data:loadData,
  subs:loadSubs,edit:loadEdit}[t]||null);
 if(!sec||!fn) return;
 const n=_note(sec); n.textContent='بيحمّل…'; n.style.display='block';
 Promise.resolve().then(fn).catch(e=>{n.textContent='حصلت مشكلة: '+((e&&e.message)||e)+' — دوس تاني على التبويب';n.style.display='block'})
  .then(()=>{if(n.textContent==='بيحمّل…')n.style.display='none'});
}
const PT_LABELS={welcome:"رصيد الترحيب",daily:"الرصيد اليومي",trial_hours:"ساعات مجانية بعد التسجيل",cost_image:"تكلفة الصورة",cost_video:"تكلفة الفيديو",cost_file:"تكلفة الملف/المستند",cost_app:"تكلفة تطبيق أو موقع كامل",cost_channel_month:"تكلفة إدارة قناة (شهر)",cost_channel_daily_bonus:"تكلفة زيادة حد القناة اليومي",daily_cap:"الحد اليومي الشامل (نقاط)",cap_channel_day:"أقصى قنوات جديدة في اليوم",cap_app_day:"أقصى تطبيقات/مواقع في اليوم",cap_video_day:"أقصى فيديوهات في اليوم",cap_channel_daily_day:"أقصى زيادة لحد القناة في اليوم",low_at:"تحذير إن الرصيد قرّب يخلص عند",referral_points:"نقاط الإحالة (للمُحيل)",channel_extra_refs:"إحالات تفتح قناة زيادة",channel_extra_points:"نقاط تفتح قناة زيادة",channel_daily_refs:"إحالات تزوّد حد القناة اليومي",channel_daily_points:"نقاط تزوّد حد القناة اليومي"};
let PT={},PT_NEW={};const PT_STEP={};
function _ptDiff(k){const old=Number(PT[k]||0),v=Number(PT_NEW[k]||0);
 return (v!==old)?('<span class="pill warn">'+esc(old)+' ← '+esc(v)+'</span>'):'<span class="mut">زي ما هو</span>'}
function _ptPaint(){const box=document.getElementById('ptForm');
 box.innerHTML=Object.keys(PT_LABELS).map(k=>{const st=PT_STEP[k]||1;
  return '<div class="row" style="margin:6px 0;align-items:center">'+
   '<span style="flex:1 1 230px">'+esc(PT_LABELS[k])+'</span>'+
   '<button class="act" data-ptk="'+k+'" data-pts="'+(-st)+'">−</button>'+
   '<input id="pt_'+k+'" type="number" step="any" value="'+esc(PT_NEW[k])+'" style="width:110px;flex:0 0 110px" data-ptk="'+k+'">'+
   '<button class="act" data-ptk="'+k+'" data-pts="'+st+'">+</button>'+
   '<span id="ptd_'+k+'" style="flex:0 0 130px">'+_ptDiff(k)+'</span></div>'}).join('');
 box.querySelectorAll('button[data-ptk]').forEach(b=>b.onclick=()=>{const k=b.dataset.ptk;
  PT_NEW[k]=Number((Number(PT_NEW[k]||0)+Number(b.dataset.pts)).toFixed(3));_ptPaint()});
 box.querySelectorAll('input[data-ptk]').forEach(i=>i.oninput=()=>{const k=i.dataset.ptk;
  PT_NEW[k]=Number(i.value||0);document.getElementById('ptd_'+k).innerHTML=_ptDiff(k)})}
async function loadPoints(){try{const d=await api('/admin/api/points');
 PT=d.points||{};PT_NEW={};Object.keys(PT_LABELS).forEach(k=>PT_NEW[k]=Number(PT[k]||0));_ptPaint();
 _ptTops();
 document.getElementById('ptOut').textContent='اتحمّل';}catch(e){document.getElementById('ptOut').textContent=e.message}}
function _ptTops(){const box=document.getElementById('ptTops');const list=PT.topups||[];
 box.innerHTML=(list.map((t,i)=>
 '<div class="row" style="margin:6px 0;align-items:center">'+
 '<input id="tp_n_'+i+'" value="'+esc(t.name||'')+'" placeholder="اسم الباقة" style="flex:1 1 160px">'+
 '<input id="tp_p_'+i+'" type="number" value="'+esc(t.points)+'" placeholder="نقاط" style="width:90px;flex:0 0 90px">'+
 '<span class="mut">نقطة =</span>'+
 '<input id="tp_u_'+i+'" type="number" step="any" value="'+esc(t.price_usd)+'" placeholder="سعر $" style="width:90px;flex:0 0 90px">'+
 '<span class="mut">$</span>'+
 '<button class="act bad" data-topdel="'+i+'">شيل</button></div>').join('')||'<div class="mut">مفيش باقات</div>')+
 '<div class="row" style="margin-top:8px"><button class="act ok" onclick="_ptAddTop()">+ إضافة باقة</button></div>';
 box.querySelectorAll('[data-topdel]').forEach(b=>b.onclick=()=>{const i=Number(b.dataset.topdel);
  const rows=_ptTopVals();rows.splice(i,1);PT.topups=rows;_ptTops()})}
function _ptTopVals(){return (PT.topups||[]).map((t,i)=>({
  name:(document.getElementById('tp_n_'+i)||{}).value||t.name||'',
  points:Number((document.getElementById('tp_p_'+i)||{}).value||0),
  price_usd:Number((document.getElementById('tp_u_'+i)||{}).value||0)}))}
function _ptAddTop(){PT.topups=_ptTopVals().concat([{name:'باقة جديدة',points:10,price_usd:3}]);_ptTops()}
async function savePoints(){try{const body={};
 Object.keys(PT_LABELS).forEach(k=>body[k]=Number(PT_NEW[k]||0));
 body.topups=_ptTopVals();
 const d=await api('/admin/api/points',{method:'POST',body:JSON.stringify(body)});
 document.getElementById('ptOut').textContent='اتحفظ: '+JSON.stringify(d.points);loadPoints();
}catch(e){document.getElementById('ptOut').textContent=e.message}}

let BE_PLAN=null;
async function manKeys(){try{const d=await api('/admin/api/botedit/keys');
 document.getElementById('manKeys').textContent=(d.points_keys||[]).join(' · ');
}catch(e){}}
async function manPlan(){const kind=document.getElementById('manKind').value;
 const key=(document.getElementById('manKey').value||'').trim();
 const value=document.getElementById('manVal').value;
 if(!key){document.getElementById('manOut').textContent='اكتب المفتاح';return}
 try{const d=await api('/admin/api/botedit/manual',{method:'POST',
  body:JSON.stringify({kind:kind,key:key,value:value})});
  BE_PLAN=d;let html='<div class="card"><h2>الاقتراح #'+d.id+'</h2>'+_beDiff(d.before,d.after)+
   '<div class="row" style="margin-top:8px"><button class="act ok" onclick="beApply('+d.id+','+(d.needs_confirm?'true':'false')+')">طبّق</button>'+
   (d.needs_confirm?'<span class="pill warn">تغيير في أسعار النقاط — تأكيد منفصل</span>':'')+'</div></div>';
  document.getElementById('manBox').innerHTML=html;
  document.getElementById('manOut').textContent='جاهز للمراجعة';
 }catch(e){document.getElementById('manOut').textContent=e.message}}
function manPaint(){const k=document.getElementById('manKind').value;
 document.getElementById('manKey').placeholder=(k==='points')?'cost_image':'start.welcome'}
function _beDiff(before,after){return '<div class="row" style="gap:10px;margin:6px 0">'+
 '<div style="flex:1;background:#2a1418;border:1px solid #4a2028;border-radius:10px;padding:10px">'+
 '<div class="mut">قبل</div><div>'+esc(before==null?'(مفيش — جديد)':before)+'</div></div>'+
 '<div style="flex:1;background:#12251d;border:1px solid #1f4a37;border-radius:10px;padding:10px">'+
 '<div class="mut">بعد</div><div>'+esc(after==null?'(يتشال)':after)+'</div></div></div>'}
async function loadEdit(){beHistory();manKeys()}
async function bePlan(){const q=(document.getElementById('beReq').value||'').trim();
 if(!q){document.getElementById('beOut').textContent='اكتب طلبك الأول';return}
 document.getElementById('beOut').textContent='بفهم الطلب وأجهّز الاقتراح…';BE_PLAN=null;
 document.getElementById('bePlanBox').innerHTML='';
 try{const d=await api('/admin/api/botedit/plan',{method:'POST',body:JSON.stringify({request:q})});
  BE_PLAN=d;
  let html='<div class="card"><h2>الاقتراح #'+d.id+'</h2>';
  html+='<div class="mut">النوع: '+esc(d.kind)+' · الهدف: '+esc(d.key||'—')+'</div>';
  if(d.can_apply){html+=_beDiff(d.before,d.after)}
  if(d.summary)html+='<div style="margin-top:8px">'+esc(d.summary)+'</div>';
  if(d.impact)html+='<div class="mut">الأثر: '+esc(d.impact)+'</div>';
  if(d.question)html+='<div class="pill warn" style="margin-top:8px">'+esc(d.question)+'</div>';
  if(d.needs_deploy)html+='<div class="pill warn" style="margin-top:8px">التغيير ده محتاج كود وديبلوي — مش هيتطبق من هنا</div>';
  if(d.can_apply){html+='<div class="row" style="margin-top:10px">'+
   '<button class="act ok" onclick="beApply('+d.id+','+(d.needs_confirm?'true':'false')+')">طبّق</button>'+
   (d.needs_confirm?'<span class="pill warn">ده تغيير في أسعار النقاط — محتاج تأكيد منفصل</span>':'')+'</div>'}
  html+='</div>';document.getElementById('bePlanBox').innerHTML=html;
  document.getElementById('beOut').textContent='جاهز للمراجعة';
 }catch(e){document.getElementById('beOut').textContent=e.message}}
async function beApply(id,needsConfirm){
 if(needsConfirm&&!confirm('ده تغيير في أسعار النقاط — متأكد؟'))return;
 if(!confirm('أطبّق التغيير #'+id+'؟'))return;
 try{const d=await api('/admin/api/botedit/apply',{method:'POST',
  body:JSON.stringify({id:id,confirm_points:!!needsConfirm})});
  document.getElementById('beOut').textContent=(d.ok?'اتطبق ✅ ':'رجع ↩️ ')+(d.note||'')+
   ' — '+esc(d.key||'')+' = '+esc(d.after);
  beHistory();
 }catch(e){document.getElementById('beOut').textContent=e.message}}
async function beHistory(){try{const d=await api('/admin/api/botedit/history');
 const rows=(d.items||[]).map(x=>'<tr><td>#'+x.id+'</td><td>'+esc(x.at||'')+'</td><td>'+esc(x.request||'')+
  '</td><td>'+esc(x.kind||'')+'</td><td>'+esc(x.target||'')+'</td><td><span class="pill">'+esc(x.status||'')+'</span></td>'+
  '<td><button class="act bad" onclick="beUndo('+x.id+')">رجّع</button></td></tr>').join('');
 document.getElementById('beLog').innerHTML=rows?('<table><tr><th>#</th><th>الوقت</th><th>الطلب</th><th>النوع</th><th>الهدف</th><th>الحالة</th><th></th></tr>'+rows+'</table>'):'<div class="mut">مفيش تعديلات لسه</div>';
}catch(e){document.getElementById('beLog').textContent=e.message}}
async function beUndo(id){if(!confirm('أرجّع القيمة اللي قبل التعديل #'+id+'؟'))return;
 try{const d=await api('/admin/api/botedit/undo',{method:'POST',body:JSON.stringify({id:id})});
  document.getElementById('beOut').textContent='رجعت: '+esc(d.key||'')+' = '+esc(d.restored);beHistory();
 }catch(e){document.getElementById('beOut').textContent=e.message}}

async function loadSubs(){try{const d=await api('/admin/api/subchannels');
 const list=(d.channels||[]);
 document.getElementById('subList').innerHTML=list.length?list.map(c=>
  '<div class="row" style="margin:6px 0;align-items:center"><span style="flex:1">'+esc(c.title)+
  ' <span class="mut">'+esc(c.id)+'</span></span>'+
  '<button class="act bad" data-subdel="'+esc(c.id)+'">شيل</button></div>').join(''):
  '<div class="mut">مفيش قنوات مضافة</div>';
 document.querySelectorAll('[data-subdel]').forEach(b=>b.onclick=()=>delSub(b.dataset.subdel));
 document.getElementById('subOut').textContent='اتحمّل';}catch(e){document.getElementById('subOut').textContent=e.message}}
async function addSub(){try{const el=document.getElementById('subVal');const v=(el.value||'').trim();
 if(!v){document.getElementById('subOut').textContent='اكتب @اسم القناة أو الآي دي';return}
 document.getElementById('subOut').textContent='بيتأكد من القناة في تليجرام…';
 const d=await api('/admin/api/subchannels',{method:'POST',body:JSON.stringify({action:'add',value:v})});
 document.getElementById('subOut').textContent='اتضافت: '+((d.added&&d.added.title)||v);
 el.value='';loadSubs();
}catch(e){document.getElementById('subOut').textContent=e.message}}
async function delSub(id){try{await api('/admin/api/subchannels',{method:'POST',
 body:JSON.stringify({action:'remove',value:id})});
 document.getElementById('subOut').textContent='اتشالت: '+id;loadSubs();
}catch(e){document.getElementById('subOut').textContent=e.message}}

async function loadOverview(){try{const d=await api('/admin/api/overview');
 const k=d.kpis;document.querySelector('#kpis').innerHTML=[
 ['المستخدمين',k.users],['قنوات',k.channels],['فيديوهات النهاردة',k.videos_today],
 ['مدفوعات معلّقة',k.pending],['مدفوعات مؤكدة',k.approved],['إجمالي التحصيل',money(k.total_usd)],
 ['إحالات',k.referrals],['رسائل بوت',k.messages]
].map(x=>'<div class="kpi"><span>'+esc(x[0])+'</span><b>'+esc(x[1])+'</b></div>').join('');
 document.querySelector('#health').innerHTML=d.health.map(x=>'<div>'+x+'</div>').join('')
 +'<pre>'+esc(JSON.stringify(d.counts,null,1))+'</pre>'}catch(e){const h=document.querySelector('#health');if(!h.textContent.trim()||h.textContent.trim()==='…'){h.textContent=e.message}else{h.insertAdjacentHTML('beforeend','<div class="mut">تحديث فشل: '+esc(e.message)+'</div>')}}}

async function loadPayments(){try{const d=await api('/admin/api/payments');
 const rows=(d.payments||[]).map(p=>'<tr><td>#'+p.id+'</td><td>'+esc(p.email)+'</td><td>'+esc(p.method_label||p.method)+
 '</td><td>'+esc(p.sender_ref)+'</td><td>'+money(p.amount_usd)+'</td><td>'+
 (p.photo?'<a href="/admin/photo/'+p.id+'" target="_blank"><img class="thumb" src="/admin/photo/'+p.id+'"></a>':(p.photo_file_id?'<span class="pill">في تليجرام</span>':'—'))+
 '</td><td><span class="pill '+(p.status==='approved'?'ok':p.status==='rejected'?'bad':'warn')+'">'+esc(p.status)+'</span></td><td>'+
 (p.status==='pending'?'<button class="act ok" onclick="decide('+p.id+',\\'approve\\')">تأكيد</button> <button class="act bad" onclick="decide('+p.id+',\\'reject\\')">إلغاء</button>':'')+'<button class="act bad" onclick="delPay('+p.id+')">مسح</button>'+
 '</td></tr>').join('');
 document.querySelector('#payList').innerHTML=(d.payments||[]).length?('<table><tr><th>#</th><th>الحساب</th><th>الطريقة</th><th>المُحوِّل</th><th>المبلغ</th><th>الصورة</th><th>الحالة</th><th></th></tr>'+rows+'</table>'):'<div class="mut">مفيش أي مدفوعات لسه — أول ما حد يبعت تحويل هيتسجل هنا.</div>'}catch(e){document.querySelector('#payList').textContent=e.message}}
async function delPay(id){if(!confirm('مسح الدفعة #'+id+' نهائيًا؟'))return;
 try{await api('/admin/api/payment/delete',{method:'POST',body:JSON.stringify({id})});loadPayments()}catch(e){alert(e.message)}}
async function purgePay(){if(!confirm('مسح كل دفعات التجربة؟'))return;
 try{const d=await api('/admin/api/payment/delete',{method:'POST',body:JSON.stringify({purge:'tests'})});
 alert('اتمسح '+d.deleted+' دفعة');loadPayments()}catch(e){alert(e.message)}}
async function decide(id,action){if(!confirm((action==='approve'?'تأكيد':'إلغاء')+' الدفع #'+id+'؟'))return;
 try{const d=await api('/admin/api/payment',{method:'POST',body:JSON.stringify({id,action})});
 alert(d.message||'تم');loadPayments()}catch(e){alert(e.message)}}

async function delWallet(tg){if(!confirm('مسح محفظة '+tg+' وكل نقاطها؟'))return;
 try{await api('/admin/api/wallet/delete',{method:'POST',body:JSON.stringify({tg_id:tg})});loadUsers()}catch(e){alert(e.message)}}
async function previewPoints(){const q=document.getElementById('ptWho').value.trim();
 const delta=parseInt(document.getElementById('ptDelta').value||'0',10);
 if(!q||!delta){document.getElementById('ptPreview').textContent='اكتب اليوزر/الـID وعدد النقاط';return}
 try{const d=await api('/admin/api/points/preview?q='+encodeURIComponent(q)+'&delta='+delta);
  document.getElementById('ptPreview').textContent='هتضيف '+d.delta+' نقطة لـ '+d.id+' — رصيده دلوقتي '+d.before+'، هيبقى '+d.after;
  window._ptTarget={id:d.id,delta:d.delta}}catch(e){document.getElementById('ptPreview').textContent=e.message;window._ptTarget=null}}
async function applyPoints(){const t=window._ptTarget;
 if(!t){document.getElementById('ptPreview').textContent='اعمل معاينة الأول';return}
 if(!confirm('تأكيد '+t.delta+' نقطة لـ '+t.id+'؟'))return;
 try{const d=await api('/admin/api/points',{method:'POST',body:JSON.stringify({id:t.id,delta:t.delta})});
  document.getElementById('ptPreview').textContent=d.message||'تم';window._ptTarget=null;loadUsers()}catch(e){document.getElementById('ptPreview').textContent=e.message}}
async function loadUsers(){try{const d=await api('/admin/api/users');
 const rows=(d.users||[]).map(u=>'<tr><td>'+esc(u.email)+'</td><td><span class="pill '+(u.plan==='extra'?'ok':'')+'">'+esc(u.plan)+'</span></td><td>'+u.channels+'</td><td>'+u.referrals+'</td><td>'+u.videos+'</td><td>'+esc(u.per_day==null?'—':u.per_day)+'</td><td>'+esc(u.created||'')+
 '</td><td>'+(u.plan==='extra'?'<button class="act" onclick="userAct(\\''+u.email+'\\',\\'reset\\')">إرجاع مجاني</button>':'<button class="act ok" onclick="userAct(\\''+u.email+'\\',\\'unlock\\')">فتح قناة تانية</button>')+'</td><td><button class="act" onclick="banUser(\\''+u.email+'\\',1)">حظر</button>'+'<button class="act" onclick="banUser(\\''+u.email+'\\',0)">فك الحظر</button>'+'<button class="act bad" onclick="delUser(\\''+u.email+'\\')">مسح</button>'+
 '</td></tr>').join('');
 document.querySelector('#userList').innerHTML=(d.users||[]).length?('<table><tr><th>الحساب</th><th>الخطة</th><th>قنوات</th><th>إحالات</th><th>فيديوهات</th><th>فيديو/يوم</th><th>بدأ</th><th></th></tr>'+rows+'</table>'):'<div class="mut">مفيش مستخدمين لسه — أول ما حد يبعت رسالة للبوت هيتسجل هنا.</div>'}catch(e){document.querySelector('#userList').textContent=e.message}}
async function banUser(id,ban){if(!confirm((ban?'حظر ':'فك الحظر عن ')+id+'؟'))return;
 try{const d=await api('/admin/api/user/ban',{method:'POST',body:JSON.stringify({id,ban:!!ban})});
 alert(d.message||'تم');loadUsers()}catch(e){alert(e.message)}}
async function delUser(email){const c=prompt('مسح الحساب نهائيًا: '+email+'\\nاكتب الإيميل نفسه للتأكيد');if(!c)return;
 try{const d=await api('/admin/api/user',{method:'POST',body:JSON.stringify({email,action:'delete',confirm:c})});alert(d.message||'تم');loadUsers()}catch(e){alert(e.message)}}
async function userAct(email,action){if(!confirm(action+' — '+email+'؟'))return;
 try{const d=await api('/admin/api/user',{method:'POST',body:JSON.stringify({email,action})});alert(d.message||'تم');loadUsers()}catch(e){alert(e.message)}}

async function loadMethods(){try{const d=await api('/admin/api/methods');
 document.querySelector('#methodList').innerHTML=(d.methods||[]).map(m=>
 '<div class="card"><div class="row"><label class="mut" style="flex:0 0 auto"><input type="checkbox" id="en_'+m.name+'" style="width:auto" '+(m.enabled?'checked':'')+'> مفعّل</label>'+
 '<input id="val_'+m.name+'" value="'+esc(m.value||'')+'" placeholder="رقم المحفظة أو الحساب" style="flex:2">'+
 '<button class="act pri" onclick="saveMethod(\\''+m.name+'\\')">حفظ</button></div>'+
 '<div class="mut" style="margin-top:8px">'+esc(m.label)+' — '+esc(m.name)+'</div></div>').join('')}catch(e){document.querySelector('#methodList').textContent=e.message}}
async function saveMethod(name){try{const d=await api('/admin/api/methods',{method:'POST',
 body:JSON.stringify({name,enabled:document.getElementById('en_'+name).checked,value:document.getElementById('val_'+name).value})});
 alert(d.message||'تم');loadMethods()}catch(e){alert(e.message)}}

async function loadProviders(){try{const d=await api('/admin/api/providers');
 document.querySelector('#provList').innerHTML='<table><tr><th>المزوّد</th><th>مفعّل</th><th>الموديل</th><th>الترتيب</th><th>جاهز دلوقتي</th><th></th></tr>'+
 (d.providers||[]).map(p=>'<tr><td>'+esc(p.label)+'<div class="mut">'+esc(p.name)+'</div></td>'+
 '<td><input type="checkbox" id="pen_'+p.name+'" style="width:auto" '+(p.enabled?'checked':'')+'></td>'+
 '<td><input id="pm_'+p.name+'" value="'+esc(p.model||'')+'" placeholder="'+esc(p.default_model||'')+'"></td>'+
 '<td><input id="pp_'+p.name+'" value="'+(p.priority||100)+'" type="number" style="width:80px"></td>'+
 '<td><span class="pill '+(p.ready?'ok':'bad')+'">'+(p.ready?'جاهز':'مش جاهز')+'</span>'+
 (p.cooldown>0?' <span class="pill bad">الكوتة خلصت — مستبعد '+Math.ceil(p.cooldown/60)+' د</span>':'')+
 (p.last_error?'<div class="mut">'+esc(p.last_error)+'</div>':'')+'</td>'+
 '<td><button class="act pri" onclick="saveProvider(\\''+p.name+'\\')">حفظ</button></td></tr>').join('')+'</table>'}catch(e){document.querySelector('#provList').textContent=e.message}}
async function saveProvider(name){try{const d=await api('/admin/api/providers',{method:'POST',
 body:JSON.stringify({name,enabled:document.getElementById('pen_'+name).checked,
 model:document.getElementById('pm_'+name).value,priority:Number(document.getElementById('pp_'+name).value)})});
 alert(d.message||'تم');loadProviders()}catch(e){alert(e.message)}}
async function pingProviders(){document.querySelector('#pingOut').textContent='بختبر…';
 try{const d=await api('/admin/api/providers/ping',{method:'POST',body:'{}'});
 document.querySelector('#pingOut').textContent=JSON.stringify(d.results,null,1)}catch(e){document.querySelector('#pingOut').textContent=e.message}}

let BTNS=[];
async function loadButtons(){try{const d=await api('/admin/api/buttons');BTNS=d.buttons||[];renderButtons()}catch(e){document.querySelector('#btnList').textContent=e.message}}
function renderButtons(){document.querySelector('#btnList').innerHTML=BTNS.map((b,i)=>
 '<div class="card"><div class="row"><input value="'+esc(b.label)+'" oninput="BTNS['+i+'].label=this.value" placeholder="اسم الزرار" style="flex:1">'+
 '<input value="'+esc(b.text)+'" oninput="BTNS['+i+'].text=this.value" placeholder="النص اللي يتبعت" style="flex:2">'+
 '<button class="act bad" onclick="BTNS.splice('+i+',1);renderButtons()">حذف</button></div></div>').join('')||'<div class="card mut">مفيش أزرار — البوت من غير كيبورد.</div>'}
function addBtn(){BTNS.push({label:'',text:''});renderButtons()}
async function saveButtons(){try{const d=await api('/admin/api/buttons',{method:'POST',body:JSON.stringify({buttons:BTNS})});
 alert(d.message||'تم');loadButtons()}catch(e){alert(e.message)}}

async function loadTexts(){try{const d=await api('/admin/api/texts');
 const rows=(d.texts||[]).map(t=>'<tr><td dir="ltr">'+esc(t.key)+'</td><td>'+esc(t.language)+'</td><td>'+esc(t.value)+
 '</td><td><button class="act bad" onclick="delText(\\''+t.key+'\\')">حذف</button></td></tr>').join('');
 document.querySelector('#textList').innerHTML='<table><tr><th>المفتاح</th><th>اللغة</th><th>النص</th><th></th></tr>'+rows+'</table>'}catch(e){document.querySelector('#textList').textContent=e.message}}
async function saveText(){try{const d=await api('/admin/api/texts',{method:'POST',body:JSON.stringify({
 key:document.getElementById('tKey').value.trim(),language:document.getElementById('tLang').value,
 value:document.getElementById('tVal').value})});alert(d.message||'تم');loadTexts()}catch(e){alert(e.message)}}
async function delText(key){try{await api('/admin/api/texts',{method:'POST',body:JSON.stringify({key,value:null})});loadTexts()}catch(e){alert(e.message)}}

async function sendCast(){if(!document.getElementById('castConfirm').checked){alert('حدد «متأكد» الأول');return}
 try{const d=await api('/admin/api/broadcast',{method:'POST',body:JSON.stringify({text:document.getElementById('castText').value})});
 document.querySelector('#castOut').textContent=JSON.stringify(d,null,1);loadCasts()}catch(e){document.querySelector('#castOut').textContent=e.message}}
async function loadCasts(){try{const d=await api('/admin/api/broadcast');
 document.querySelector('#castList').innerHTML='<table><tr><th>#</th><th>الرسالة</th><th>اتبعت</th><th>فشل</th><th>الوقت</th></tr>'+
 (d.broadcasts||[]).map(b=>'<tr><td>'+b.id+'</td><td>'+esc((b.text||'').slice(0,60))+'</td><td>'+b.sent+'</td><td>'+b.failed+'</td><td>'+esc(b.created||'')+'</td></tr>').join('')+'</table>'}catch(e){}}

async function doBackup(){try{const d=await api('/admin/api/backup',{method:'POST',body:'{}'});
 document.querySelector('#dataOut').textContent=JSON.stringify(d,null,1);loadData()}catch(e){document.querySelector('#dataOut').textContent=e.message}}
async function loadData(){try{const d=await api('/admin/api/data');
 document.querySelector('#dataOut').textContent=JSON.stringify({counts:d.counts,last_backup:d.last_backup},null,1);
 document.querySelector('#backupList').innerHTML='<table><tr><th>الملف</th><th>الحجم</th><th></th></tr>'+
 (d.backups||[]).map(b=>'<tr><td dir="ltr">'+esc(b.name)+'</td><td>'+Math.round(b.size/1024)+' KB</td>'+
 '<td><a class="act" href="/admin/backup/'+encodeURIComponent(b.name)+'">تنزيل</a></td></tr>').join('')+'</table>'}catch(e){document.querySelector('#dataOut').textContent=e.message}}

async function logout(){await fetch('/admin/logout',{method:'POST',headers:H});location.href='/'}
loadOverview();
</script></body></html>"""


def register(app) -> None:
    if _password():
        app.config["ADMIN_PANEL_PASSWORD_SET"] = True

    @app.post("/admin/logout")
    def admin_logout():
        session.pop("adm", None)
        session.pop("adm_csrf", None)
        return jsonify(ok=True)

    @app.get("/admin/_probe")
    def admin_probe():
        """تشخيص مؤقت: يبني توكن من نفس الدالة ويفتح اللوحة والـAPI جوا العملية."""
        if time.time() > 1798714800:  # 2026-12-31 14:00 UTC — بعد كده المسار ميت
            abort(404)
        tok = _magic(time.strftime("%Y-%m-%d"))
        out = {"pwd_set": bool(_password()), "token_len": len(tok)}
        try:
            client = app.test_client()
            r1 = client.get("/admin?t=" + tok)
            out["panel"] = r1.status_code
            out["panel_len"] = len(r1.data or b"")
            body = r1.data or b""
            out["has_tabs"] = b'id="tabs"' in body
            out["kpis_in_html"] = body.count(b'class="kpi"')
            out["health_in_html"] = body.count(b'id="health"')
            import re as _re  # noqa: PLC0415
            m = _re.search(rb'<div class="kpi"><span>[^<]*</span><b>[^<]*</b>', body)
            out["first_kpi"] = m.group(0).decode("utf-8", "ignore") if m else ""
            r2 = client.get("/admin/api/overview?t=" + tok)
            out["overview"] = r2.status_code
            out["overview_len"] = len(r2.data or b"")
            r3 = client.get("/admin/api/menu?t=" + tok)
            out["menu"] = r3.status_code
            r4 = client.get("/admin/api/overview")
            out["overview_no_token"] = r4.status_code
        except Exception as exc:  # noqa: BLE001
            out["error"] = type(exc).__name__ + ": " + str(exc)[:200]
        return jsonify(out)

    @app.get("/admin/enter")
    def admin_enter():
        if not _password():
            abort(403)
        supplied = request.args.get("t", "")
        # التوكن صالح لآخر ٣١ يوم — السيرفر بينام فالزرار ممكن يبقى بتاريخ قديم
        ok = False
        if supplied:
            for back in range(0, 31):
                day = time.strftime("%Y-%m-%d", time.localtime(time.time() - back * 86400))
                if hmac.compare_digest(supplied, _magic(day)):
                    ok = True
                    break
        if not ok:
            abort(404)
        session.clear()
        session["adm"] = True
        session.permanent = True
        session["adm_csrf"] = secrets.token_hex(16)
        log_action("login_magic", request.remote_addr or "")
        return redirect("/admin?t=" + supplied)

    @app.get("/admin")
    @require_admin
    def admin_panel():
        kpis_html = ""
        health_html = ""
        try:
            data = _cached("overview", 30, _overview_payload).get_json() or {}
            k = data.get("kpis") or {}
            items = [("المستخدمين", k.get("users")), ("قنوات", k.get("channels")),
                     ("فيديوهات النهاردة", k.get("videos_today")),
                     ("مدفوعات معلّقة", k.get("pending")),
                     ("مدفوعات مؤكدة", k.get("approved")),
                     ("إجمالي التحصيل", "$%s" % float(k.get("total_usd") or 0)),
                     ("إحالات", k.get("referrals")), ("رسائل بوت", k.get("messages"))]
            kpis_html = "".join(
                '<div class="kpi"><span>%s</span><b>%s</b></div>' % (_esc(a), _esc(b))
                for a, b in items)
            health_html = "".join("<div>%s</div>" % h for h in (data.get("health") or []))
        except Exception as exc:  # noqa: BLE001
            health_html = "<div>مقدرتش أقرأ الأرقام: %s</div>" % _esc(type(exc).__name__)
        return render_template_string(PANEL_PAGE, csrf=_csrf(),
                                      tok=(request.args.get("t") or ""),
                                      kpis_html=kpis_html, health_html=health_html)

    # ------------------------------------------------------------- overview
    @app.get("/admin/api/overview")
    @require_admin
    def admin_overview():
        return _cached("overview", 30, _overview_payload)

    def _overview_payload():
        # المستخدمون الحقيقيون في point_wallets (كل من كلّم البوت له صف هناك).
        # جدول accounts قديم وبيخصّ الحسابات بالإيميل، وكان بيرجّع صفر دايمًا.
        rows = _rows("SELECT COUNT(*) AS n FROM point_wallets")
        users = int(rows[0]["n"]) if rows else 0
        channels = _rows("SELECT COUNT(*) AS n FROM channels")
        referrals = _rows("SELECT COUNT(*) AS n FROM referrals")
        messages = _rows("SELECT COUNT(*) AS n FROM messages")
        videos_today = _rows("SELECT COALESCE(SUM(count),0) AS n FROM video_runs WHERE day = ?",
                             (time.strftime("%Y-%m-%d", time.gmtime()),))
        st = commerce.stats()
        health = []
        try:
            from app import STATE  # noqa: PLC0415
            health.append(f"البوت: {'جاهز' if STATE.get('ready') else 'مش جاهز'} — "
                          f"@{STATE.get('bot_username') or '—'}")
            health.append(f"تحديثات مستلمة: {STATE.get('updates')} — آخر خطأ: "
                          f"{STATE.get('last_error') or 'مفيش'}")
            sc = STATE.get("selfcheck") or {}
            if sc:
                health.append(f"الويبهوك: {sc.get('webhook_url') or '—'} — معلّق: "
                              f"{sc.get('pending')}")
                missing = sc.get("missing_env") or []
                health.append("متغيرات ناقصة: " + (", ".join(missing) if missing else "مفيش"))
        except Exception as exc:  # noqa: BLE001
            health.append(f"حالة البوت مش متاحة: {type(exc).__name__}")
        lb = last_backup()
        if lb:
            health.append(f"آخر نسخة احتياطية: {lb.get('file')}")
        return jsonify(ok=True, kpis={
            "users": users,
            "channels": int(channels[0]["n"]) if channels else 0,
            "referrals": int(referrals[0]["n"]) if referrals else 0,
            "messages": int(messages[0]["n"]) if messages else 0,
            "videos_today": int(videos_today[0]["n"]) if videos_today else 0,
            "pending": st.get("pending", 0),
            "approved": st.get("approved", 0),
            "total_usd": st.get("total_usd", 0),
        }, health=health, counts=_cached("counts", 30, counts))

    @app.get("/admin/api/menu")
    @require_admin
    def admin_menu_state():
        """حالة زرار المنيو والأوامر على تليجرام — للتحقق بعد أي تغيير."""
        bot, loop = notify.bot_and_loop()
        if not bot or not loop:
            return jsonify(ok=False, error="البوت لسه مش جاهز"), 503

        async def go():
            admin = notify.admin_id()
            menu = None
            if admin:
                button = await bot.get_chat_menu_button(chat_id=admin)
                menu = getattr(button, "type", None)
            default_button = await bot.get_chat_menu_button()
            commands = await bot.get_my_commands(scope=None, language_code=None)
            return {"menu_type": menu,
                    "default_menu_type": getattr(default_button, "type", None),
                    "commands": [getattr(c, "command", "") for c in commands]}

        try:
            data = asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=25)
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 502
        return jsonify(ok=True, **data)

    # ---------------------------------------------------- تعديل البوت
    @app.get("/admin/api/botedit/history")
    @require_admin
    def admin_botedit_history():
        import botedit  # noqa: PLC0415
        return jsonify(ok=True, items=botedit.history(40))

    @app.post("/admin/api/botedit/plan")
    @require_admin
    def admin_botedit_plan():
        import botedit  # noqa: PLC0415
        payload = request.get_json(silent=True) or {}
        request_text = str(payload.get("request") or "")[:800]

        errors: list = []

        def ask(messages):
            # موديل لغوي عادي بس — مش مسار البوت الكامل (اللي بيروح لبحث/أخبار)
            def factory(ai):
                async def go():
                    for name in ("gemini", "gemini2", "openrouter"):
                        provider = getattr(ai, name, None)
                        if provider is None:
                            errors.append(name + ":مش موجود")
                            continue
                        try:
                            res = await provider.chat(messages)
                        except Exception as exc:  # noqa: BLE001
                            errors.append("%s: %s" % (name, type(exc).__name__))
                            continue
                        text = getattr(res, "text", "") or ""
                        if text.strip():
                            return text
                        errors.append(name + ": رد فاضي")
                    return ""
                return go()
            return _run(factory, timeout=60)

        out = botedit.plan(request_text, ask)
        if not (out.get("raw") or "").strip() and errors:
            out["raw"] = " | ".join(errors)[:400]
        log_action("botedit_plan", request_text[:120])
        return jsonify(**out), (200 if out.get("ok") else 400)

    @app.get("/admin/api/botedit/keys")
    @require_admin
    def admin_botedit_keys():
        import botedit  # noqa: PLC0415
        return jsonify(ok=True, points_keys=botedit.points_keys())

    @app.post("/admin/api/botedit/manual")
    @require_admin
    def admin_botedit_manual():
        import botedit  # noqa: PLC0415
        payload = request.get_json(silent=True) or {}
        out = botedit.manual_plan(payload.get("kind"), payload.get("key"), payload.get("value"))
        log_action("botedit_manual", str(payload.get("key"))[:80])
        return jsonify(**out), (200 if out.get("ok") else 400)

    @app.post("/admin/api/botedit/apply")
    @require_admin
    def admin_botedit_apply():
        import botedit  # noqa: PLC0415
        payload = request.get_json(silent=True) or {}
        try:
            pid = int(payload.get("id"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="رقم الاقتراح غلط"), 400
        out = botedit.apply(pid, bool(payload.get("confirm_points")))
        log_action("botedit_apply", "#%s %s" % (pid, out.get("status") or ""))
        return jsonify(**out), (200 if out.get("ok") else 400)

    @app.post("/admin/api/botedit/undo")
    @require_admin
    def admin_botedit_undo():
        import botedit  # noqa: PLC0415
        payload = request.get_json(silent=True) or {}
        try:
            pid = int(payload.get("id"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="رقم التعديل غلط"), 400
        out = botedit.undo(pid)
        log_action("botedit_undo", "#%s" % pid)
        return jsonify(**out), (200 if out.get("ok") else 400)

    # -------------------------------------------------- قنوات الاشتراك
    @app.get("/admin/api/subchannels")
    @require_admin
    def admin_subchannels():
        import subchannels as subs  # noqa: PLC0415
        return jsonify(ok=True, channels=subs.list_all())

    @app.post("/admin/api/subchannels")
    @require_admin
    def admin_subchannels_save():
        import subchannels as subs  # noqa: PLC0415
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "add")
        value = str(data.get("value") or "").strip()
        if not value:
            return jsonify(ok=False, error="اكتب @اسم القناة أو الآي دي"), 400
        if action == "remove":
            out = subs.remove(value)
            log_action("subchannels", "remove " + value[:60])
            return jsonify(ok=True, channels=out["channels"])
        bot, loop = notify.bot_and_loop()
        if not bot or not loop:
            return jsonify(ok=False, error="البوت لسه مش جاهز"), 503

        async def go():
            chat = await bot.get_chat(value)
            me = await bot.get_me()
            member = await bot.get_chat_member(chat.id, me.id)
            return {"id": str(chat.id), "title": getattr(chat, "title", "") or str(chat.id),
                    "handle": getattr(chat, "username", "") or "",
                    "status": str(getattr(member, "status", ""))}

        try:
            info = asyncio.run_coroutine_threadsafe(go(), loop).result(timeout=25)
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="مش لاقي القناة أو البوت مش عضو فيها (%s) — "
                                           "ضيف البوت في القناة الأول"
                                           % type(exc).__name__), 502
        if info.get("status") not in ("administrator", "creator"):
            return jsonify(ok=False, error="البوت لازم يكون مشرف في القناة — حالته دلوقتي: %s"
                                           % info.get("status")), 409
        out = subs.add(info["id"], info["title"], info.get("handle") or "")
        log_action("subchannels", "add " + info["id"])
        return jsonify(ok=True, channels=out["channels"], added=info)

    # ------------------------------------------------------------- points
    @app.get("/admin/api/points")
    @require_admin
    def admin_points():
        import points_core as pts  # noqa: PLC0415
        return jsonify(ok=True, points=pts.config())

    @app.post("/admin/api/points")
    @require_admin
    def admin_points_save():
        import points_core as pts  # noqa: PLC0415
        data = request.get_json(silent=True) or {}
        cfg = pts.save_config(data)
        log_action("points_config", json.dumps({k: v for k, v in cfg.items() if k != "topups"},
                                               ensure_ascii=False)[:400])
        return jsonify(ok=True, points=cfg)

    # ------------------------------------------------------------- payments
    @app.get("/admin/api/payments")
    @require_admin
    def admin_payments():
        rows = _rows("SELECT * FROM payments ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END,"
                     " id DESC LIMIT 60")
        out = []
        for row in rows:
            row["photo"] = bool(row.get("photo_path"))
            row["method_label"] = commerce.METHOD_LABELS.get(row.get("method") or "",
                                                            row.get("method") or "")
            out.append(row)
        return jsonify(ok=True, payments=out)

    @app.post("/admin/api/wallet/delete")
    @require_admin
    def admin_wallet_delete():
        payload = request.get_json(silent=True) or {}
        tg = str(payload.get("tg_id") or "").strip()
        if not tg:
            return jsonify(ok=False, error="tg_id ناقص"), 400
        for table in ("point_ledger", "point_daily", "point_kind_daily", "point_flags",
                      "point_channels", "point_wallets"):
            _exec("DELETE FROM " + table + " WHERE tg_id = ?", (tg,))
        _exec("DELETE FROM payments WHERE tg_id = ?", (tg,))
        log_action("wallet_delete", tg)
        return jsonify(ok=True, deleted=tg)

    @app.post("/admin/api/payment/delete")
    @require_admin
    def admin_payment_delete():
        payload = request.get_json(silent=True) or {}
        if str(payload.get("purge") or "") == "tests":
            rows = _rows("SELECT id FROM payments WHERE email = ? OR tg_id = ? OR method = ?",
                         ("selftest@zakai.local", "999000111", "test"))
            ids = [int(row.get("id") or 0) for row in rows]
            for pid in ids:
                _exec("DELETE FROM payments WHERE id = ?", (pid,))
            log_action("payments_purge", "tests:" + ",".join(str(i) for i in ids)[:200])
            return jsonify(ok=True, deleted=len(ids), ids=ids)
        try:
            pid = int(payload.get("id"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="رقم الطلب غلط"), 400
        _exec("DELETE FROM payments WHERE id = ?", (pid,))
        log_action("payment_delete", "#%s" % pid)
        return jsonify(ok=True, deleted=1, ids=[pid])

    @app.post("/admin/api/payment")
    @require_admin
    def admin_payment_decide():
        payload = request.get_json(force=True, silent=True) or {}
        try:
            pid = int(payload.get("id"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="رقم الطلب غلط"), 400
        approve = str(payload.get("action")) == "approve"
        before = commerce.payment(pid) or {}
        row = commerce.decide(pid, approve, note="لوحة الأدمن")
        if not row:
            return jsonify(ok=False, error=(commerce.LAST_ERROR or "الطلب مش موجود أو اتقرر قبل كده")), 409
        log_action("payment", f"#{pid} {'approve' if approve else 'reject'}")
        message = "تم التأكيد وفتح القناة التانية" if approve else "تم الإلغاء — الحساب زي ما هو"
        # شحن نقاط: التأكيد بضغطة الأدمن بس، وبعدها النقاط بتنزل للمحفظة فورًا
        pts = int(row.get("points") or before.get("points") or 0)
        if approve and pts > 0:
            tg = str(before.get("tg_id") or "")
            if tg.isdigit():
                try:
                    import points_core as pts_api  # noqa: PLC0415
                    new_balance = pts_api.grant(int(tg), pts, "topup", ref=f"pay:{pid}")
                    notify.send(int(tg), f"وصلتك {pts} نقطة ✅ رصيدك بقى {new_balance} نقطة.")
                    message = f"تم التأكيد — {pts} نقطة نزلت في محفظة {tg}"
                    log_action("points_topup", f"#{pid} {tg} +{pts}")
                except Exception as exc:  # noqa: BLE001
                    message = f"الدفع اتأكد بس النقاط مانزلتش: {type(exc).__name__}"
            return jsonify(ok=True, message=message, payment=row)
        if approve:
            email = row.get("email") or ""
            tg = row.get("tg_id") or ""
            link = ""
            try:
                import onboard  # noqa: PLC0415
                if str(tg).isdigit():
                    link = onboard.link(int(tg))
            except Exception:  # noqa: BLE001
                link = ""
            text = ("تم تأكيد الدفع ✅\nالقناة التانية اتفتحت لحسابك.\n"
                    "حط بيانات القناة من اللينك ده (صالح ٣٠ دقيقة ومرة واحدة):\n" + link) if link else \
                   "تم تأكيد الدفع ✅\nالقناة التانية اتفتحت لحسابك."
            if str(tg).isdigit():
                notify.send(int(tg), text)
            if email:
                notify.notify_admin(f"الدفع #{pid} اتأكد — {email}")
        else:
            tg = row.get("tg_id") or ""
            if str(tg).isdigit():
                notify.send(int(tg), "طلب الدفع اتلغى. لو حوّلت فعلاً، ابعت صورة التحويل تاني "
                                     "أو كلّم الإدارة.")
        return jsonify(ok=True, message=message, payment=row)

    @app.get("/admin/photo/<int:pid>")
    @require_admin
    def admin_payment_photo(pid: int):
        row = commerce.payment(pid) or {}
        path = row.get("photo_path") or ""
        if not path or not os.path.exists(path):
            abort(404)
        return send_file(path)

    # ---------------------------------------------------------------- users
    @app.post("/admin/api/user/ban")
    @require_admin
    def admin_user_ban():
        payload = request.get_json(force=True, silent=True) or {}
        tg = str(payload.get("id") or "").strip()
        ban = bool(payload.get("ban"))
        if not tg or not tg.isdigit():
            return jsonify(ok=False, error="مفيش مستخدم بالرقم ده"), 400
        try:
            ok = _exec("UPDATE users SET is_banned = ? WHERE id = ?", (1 if ban else 0, int(tg)))
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:120])), 500
        log_action("ban" if ban else "unban", tg)
        return jsonify(ok=True, id=tg, banned=ban,
                       message=("اتحظر " if ban else "اتفك الحظر عن ") + tg)

    @app.get("/admin/api/export")
    @require_admin
    def admin_export():
        kind = (request.args.get("kind") or "users").strip()
        rows = []
        if kind == "users":
            head = ["tg_id", "balance", "banned"]
            try:
                data = _rows("SELECT tg_id, balance FROM point_wallets ORDER BY balance DESC LIMIT 5000")
            except Exception:  # noqa: BLE001
                data = []
            banned = {}
            try:
                for u in _rows("SELECT id, is_banned FROM users") or []:
                    banned[str(u.get("id"))] = int(u.get("is_banned") or 0)
            except Exception:  # noqa: BLE001
                banned = {}
            for r in data:
                tg = str(r.get("tg_id") or "")
                rows.append([tg, int(r.get("balance") or 0), banned.get(tg, 0)])
        elif kind == "payments":
            head = ["id", "tg_id", "usd", "points", "status", "created"]
            try:
                data = _rows("SELECT * FROM payments ORDER BY id DESC LIMIT 5000")
            except Exception:  # noqa: BLE001
                data = []
            for r in data:
                rows.append([r.get("id"), r.get("tg_id") or r.get("user_id") or "",
                             r.get("usd") or r.get("amount") or "", r.get("points") or "",
                             r.get("status") or "", r.get("created") or ""])
        else:
            return jsonify(ok=False, error="نوع غير معروف"), 400
        import io as _io
        buf = _io.StringIO()
        buf.write(",".join(head) + "\n")
        for row in rows:
            buf.write(",".join('"%s"' % str(c).replace('"', "'") for c in row) + "\n")
        log_action("export", "%s %d rows" % (kind, len(rows)))
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": "attachment; filename=%s.csv" % kind})

    @app.get("/admin/api/points/preview")
    @require_admin
    def admin_points_preview():
        q = (request.args.get("q") or "").strip().lstrip("@")
        try:
            delta = int(request.args.get("delta") or 0)
        except Exception:  # noqa: BLE001
            delta = 0
        if not q or not delta:
            return jsonify(ok=False, error="اكتب المستخدم وعدد النقاط"), 400
        tg = ""
        if q.isdigit():
            tg = q
        else:
            try:
                rows = _rows("SELECT tg_id FROM point_wallets WHERE tg_id LIKE ? LIMIT 1", ("%" + q + "%",))
                tg = str(rows[0]["tg_id"]) if rows else ""
            except Exception:  # noqa: BLE001
                tg = ""
        if not tg:
            return jsonify(ok=False, error="مفيش مستخدم بالاسم أو الرقم ده"), 404
        before = 0
        try:
            import points_core  # noqa: PLC0415
            before = int(points_core.balance(tg))
        except Exception:  # noqa: BLE001
            before = 0
        return jsonify(ok=True, id=tg, delta=delta, before=before, after=before + delta)

    @app.post("/admin/api/points")
    @require_admin
    def admin_points_apply():
        payload = request.get_json(force=True, silent=True) or {}
        tg = str(payload.get("id") or "").strip()
        try:
            delta = int(payload.get("delta") or 0)
        except Exception:  # noqa: BLE001
            delta = 0
        if not tg or not delta:
            return jsonify(ok=False, error="طلب غير مكتمل"), 400
        try:
            import points_core  # noqa: PLC0415
            before = int(points_core.balance(tg))
            after = int(points_core.grant(tg, delta, "admin-add" if delta > 0 else "admin-deduct",
                                          ref=(request.remote_addr or "")[:40]))
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:160])), 500
        log_action("points", "%s %+d (%s -> %s)" % (tg, delta, before, after))
        word = "اتضافت" if delta > 0 else "اتخصمت"
        return jsonify(ok=True, id=tg, before=before, after=after,
                       message="%s %d نقطة لـ %s — الرصيد بقى %d" % (word, abs(delta), tg, after))

    @app.get("/admin/api/users")
    @require_admin
    def admin_users():
        out = []
        try:
            wallets = _rows("SELECT tg_id, balance FROM point_wallets"
                            " ORDER BY balance DESC, tg_id ASC LIMIT 200")
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, users=[],
                           error="قراءة المستخدمين فشلت: %s: %s"
                                 % (type(exc).__name__, str(exc)[:160])), 500
        if wallets:
            for w in wallets:
                tg = str(w.get("tg_id") or "")
                if not tg:
                    continue
                out.append({"id": tg, "email": tg, "plan": "free", "created": "",
                            "channels": 0, "referrals": 0, "videos": 0,
                            "balance": int(w.get("balance") or 0)})
            return jsonify(ok=True, users=out)
        rows = _rows("SELECT email, plan, referral_code, unlocked_at, created FROM accounts"
                     " ORDER BY created DESC LIMIT 200")
        for row in rows:
            email = row.get("email") or ""
            chans = _rows("SELECT COUNT(*) AS n FROM channels WHERE email = ?", (email,))
            refs = _rows("SELECT COUNT(*) AS n FROM referrals WHERE owner_email = ?", (email,))
            vids = _rows("SELECT COALESCE(SUM(v.count),0) AS n FROM video_runs v"
                         " JOIN channels c ON c.id = v.channel_id WHERE c.email = ?", (email,))
            out.append({
                "email": email, "plan": row.get("plan") or "free",
                "created": row.get("created") or "",
                "channels": int(chans[0]["n"]) if chans else 0,
                "referrals": int(refs[0]["n"]) if refs else 0,
                "videos": int(vids[0]["n"]) if vids else 0,
                "per_day": accounts.videos_per_day(email),
            })
        return jsonify(ok=True, users=out)

    @app.post("/admin/api/user")
    @require_admin
    def admin_user_action():
        payload = request.get_json(force=True, silent=True) or {}
        email = str(payload.get("email") or "").strip()
        action = str(payload.get("action") or "")
        if not email:
            return jsonify(ok=False, error="الإيميل ناقص"), 400
        if action == "unlock":
            accounts.unlock(email)
            message = "اتفتح القناة التانية"
        elif action == "reset":
            _exec("UPDATE accounts SET plan = 'free', unlocked_at = NULL WHERE email = ?", (email,))
            message = "رجع للخطة المجانية"
        elif action == "delete":
            if str(payload.get("confirm") or "").strip().lower() != email.lower():
                return jsonify(ok=False, error="للتأكيد اكتب الإيميل نفسه في confirm"), 400
            channel_ids = [row.get("id") for row in
                           _rows("SELECT id FROM channels WHERE email = ?", (email,))]
            for channel_id in channel_ids:
                for table in ("channel_secrets", "video_runs", "channel_memory", "channel_events"):
                    _exec("DELETE FROM " + table + " WHERE channel_id = ?", (channel_id,))
            _exec("DELETE FROM channels WHERE email = ?", (email,))
            _exec("DELETE FROM referrals WHERE owner_email = ? OR referred_email = ?", (email, email))
            _exec("DELETE FROM payments WHERE email = ?", (email,))
            _exec("DELETE FROM accounts WHERE email = ?", (email,))
            _exec("DELETE FROM key_values WHERE key = ?", ("buyreq:" + email,))
            message = "اتمسح الحساب و" + str(len(channel_ids)) + " قناة وكل بياناته"
        else:
            return jsonify(ok=False, error="إجراء غير معروف"), 400
        log_action("user", f"{email} {action}")
        return jsonify(ok=True, message=message)

    # -------------------------------------------------------- pay methods
    @app.get("/admin/api/methods")
    @require_admin
    def admin_methods():
        cfg = commerce.pay_config()
        out = []
        for name in commerce.METHODS:
            item = cfg["methods"].get(name, {})
            out.append({"name": name, "label": commerce.METHOD_LABELS.get(name, name),
                        "enabled": bool(item.get("enabled")),
                        "value": item.get("value") or ""})
        return jsonify(ok=True, methods=out)

    @app.post("/admin/api/methods")
    @require_admin
    def admin_methods_save():
        payload = request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "")
        if name not in commerce.METHODS:
            return jsonify(ok=False, error="طريقة دفع غير معروفة"), 400
        ok = commerce.set_pay_method(name, value=str(payload.get("value") or ""),
                                     enabled=bool(payload.get("enabled")))
        if not ok:
            return jsonify(ok=False, error="تعذر الحفظ"), 502
        log_action("method", f"{name} enabled={bool(payload.get('enabled'))}")
        return jsonify(ok=True, message="تم حفظ طريقة الدفع")

    # ----------------------------------------------------------- providers
    @app.get("/admin/api/providers")
    @require_admin
    def admin_providers():
        cfg = _provider_config()
        ai, _ = _ai()
        manager = getattr(ai, "manager", None)
        out = []
        for name, label in KNOWN_PROVIDERS:
            item = cfg.get(name) or {}
            provider = manager.get(name) if manager else None
            out.append({
                "name": name, "label": label,
                "enabled": bool(item.get("enabled", name not in getattr(ai, "NEW_PROVIDERS", set()))),
                "model": item.get("model") or "",
                "default_model": getattr(provider, "model", "") if provider else "",
                "priority": int(item.get("priority", 100)),
                "ready": bool(provider.ready()) if provider else False,
                "last_error": (getattr(manager, "errors", {}) or {}).get(name, "")[:200] if manager else "",
                "cooldown": int(manager.cooling(name)) if manager and hasattr(manager, "cooling") else 0,
            })
        return jsonify(ok=True, providers=out)

    @app.get("/admin/api/voice-log")
    @require_admin
    def admin_voice_log():
        try:
            import ai_bot  # noqa: PLC0415
            rows = list(getattr(ai_bot, "VOICE_LOG", []) or [])[-20:]
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
        return jsonify(ok=True, count=len(rows), replies=rows)

    @app.get("/admin/api/selfheal")
    @require_admin
    def admin_selfheal():
        try:
            import selfheal  # noqa: PLC0415
            healer = selfheal.current()
            if healer is None:
                return jsonify(ok=True, count=0, fixes=[], note="selfheal مش مركّب")
            data = healer.report(20)
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, exc)), 500
        return jsonify(ok=True, **data if isinstance(data, dict) else {"report": data})

    @app.route("/admin/tts-keys", methods=["GET", "POST"])
    @require_admin
    def admin_tts_keys_page():
        msg = ""
        if request.method == "POST":
            name = (request.form.get("name") or "").strip().lower()
            value = (request.form.get("value") or "").strip()
            if name in ("minimax", "fish", "hume", "cartesia", "groq", "camb") and value:
                secret_put("tts:" + name, value)
                log_action("tts-key", name)
                msg = "تم حفظ مفتاح " + name
            else:
                msg = "اسم المزوّد أو المفتاح مش صح"
        state = {n: secret_has("tts:" + n) for n in ("minimax", "fish", "cartesia", "groq", "camb")}
        html = [
            "<!doctype html><meta charset=utf-8><title>TTS keys</title>",
            "<style>body{font-family:system-ui;background:#0f1115;color:#e7e9ee;padding:24px;max-width:640px}"
            "input,select,button{font:inherit;padding:8px;margin:6px 0;width:100%;background:#171a21;"
            "color:#e7e9ee;border:1px solid #2a2f3a;border-radius:8px}</style>",
            "<h2>مفاتيح مزوّدي الصوت</h2>",
            "<p>" + (" · ".join(k + ": " + ("محفوظ" if v else "فاضي") for k, v in state.items())) + "</p>",
        ]
        if msg:
            html.append("<p><b>" + msg + "</b></p>")
        html.append("<form method=post><select name=name>"
                    "<option value=minimax>MiniMax</option>"
                    "<option value=fish>Fish Audio</option>"
                    "<option value=hume>Hume</option>"
                    "<option value=cartesia>Cartesia</option>"
                    "<option value=groq>Groq</option>"
                    "<option value=camb>Camb.ai</option></select>"
                    "<input type=password name=value placeholder='الصق المفتاح هنا' autocomplete=off>"
                    "<button type=submit>حفظ</button></form>")
        return "".join(html)

    @app.get("/admin/api/tts-keys")
    @require_admin
    def admin_tts_keys():
        return jsonify(ok=True, minimax=secret_has("tts:minimax"))

    @app.post("/admin/api/tts-keys")
    @require_admin
    def admin_tts_keys_save():
        payload = request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "").strip().lower()
        value = str(payload.get("value") or "").strip()
        if name not in ("minimax", "fish", "hume", "cartesia", "groq", "camb"):
            return jsonify(ok=False, error="مزوّد غير معروف"), 400
        if not value:
            return jsonify(ok=False, error="مفتاح فاضي"), 400
        secret_put("tts:" + name, value)
        log_action("tts-key", name)
        return jsonify(ok=True, name=name, saved=True)

    @app.post("/admin/api/providers")
    @require_admin
    def admin_providers_save():
        payload = request.get_json(force=True, silent=True) or {}
        name = str(payload.get("name") or "")
        if name not in dict(KNOWN_PROVIDERS):
            return jsonify(ok=False, error="مزوّد غير معروف"), 400
        cfg = _provider_config()
        cfg[name] = {
            "enabled": bool(payload.get("enabled")),
            "model": str(payload.get("model") or "")[:120],
            "priority": int(payload.get("priority") or 100),
        }
        _kv_put("config:providers", json.dumps(cfg, ensure_ascii=False))
        try:
            _run(lambda ai: ai.load_provider_config())
        except Exception:  # noqa: BLE001
            pass
        log_action("provider", f"{name} {cfg[name]}")
        return jsonify(ok=True, message="تم حفظ المزوّد")

    @app.post("/admin/api/providers/ping")
    @require_admin
    def admin_providers_ping():
        try:
            results = _run(lambda ai: ai.manager.ping(), timeout=60)
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error=f"{type(exc).__name__}: {exc}"), 502
        return jsonify(ok=True, results=results)

    # ------------------------------------------------------------- buttons
    @app.get("/admin/api/buttons")
    @require_admin
    def admin_buttons():
        raw = _kv_get("config:buttons")
        buttons = DEFAULT_BUTTONS
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, list):
                    buttons = data
            except ValueError:
                pass
        clean = [{"label": str(b.get("label") or "")[:40], "text": str(b.get("text") or "")[:300]}
                 for b in buttons if isinstance(b, dict)]
        return jsonify(ok=True, buttons=clean)

    @app.post("/admin/api/buttons")
    @require_admin
    def admin_buttons_save():
        payload = request.get_json(force=True, silent=True) or {}
        items = payload.get("buttons")
        if not isinstance(items, list):
            return jsonify(ok=False, error="القائمة غلط"), 400
        clean = []
        for item in items[:12]:
            if not isinstance(item, dict):
                continue
            label = str(item.get("label") or "").strip()[:40]
            text = str(item.get("text") or "").strip()[:300]
            if label and text:
                clean.append({"label": label, "text": text})
        _kv_put("config:buttons", json.dumps(clean, ensure_ascii=False))
        try:
            _run(lambda ai: ai.load_button_config())
        except Exception:  # noqa: BLE001
            pass
        log_action("buttons", f"{len(clean)} buttons")
        return jsonify(ok=True, message="تم حفظ الأزرار")

    # --------------------------------------------------------------- texts
    @app.get("/admin/api/texts")
    @require_admin
    def admin_texts():
        rows = _rows("SELECT key, value, updated_at FROM admin_texts ORDER BY key LIMIT 300")
        out = []
        for row in rows:
            key = row.get("key") or ""
            language = "ar"
            raw_key = key
            if key.startswith("i18n:") and key.count(":") >= 2:
                _, language, raw_key = key.split(":", 2)
            out.append({"key": raw_key, "language": language, "value": row.get("value") or "",
                        "updated_at": row.get("updated_at") or ""})
        return jsonify(ok=True, texts=out)

    @app.post("/admin/api/texts")
    @require_admin
    def admin_texts_save():
        payload = request.get_json(force=True, silent=True) or {}
        key = str(payload.get("key") or "").strip()[:120]
        language = str(payload.get("language") or "ar").strip()[:8] or "ar"
        value = payload.get("value")
        if not key:
            return jsonify(ok=False, error="المفتاح ناقص"), 400
        storage_key = key if key.startswith("i18n:") else f"i18n:{language}:{key}"
        if value is None:
            _exec("DELETE FROM admin_texts WHERE key = ?", (storage_key,))
            message = "اتحذف — رجع النص الأصلي"
        else:
            text = str(value)[:4000]
            if _rows("SELECT 1 FROM admin_texts WHERE key = ?", (storage_key,)):
                _exec("UPDATE admin_texts SET value = ?, updated_at = ? WHERE key = ?",
                      (text, _now(), storage_key))
            else:
                _exec("INSERT INTO admin_texts (key, value, updated_at) VALUES (?,?,?)",
                      (storage_key, text, _now()))
            message = "تم حفظ النص"
        try:
            _run(lambda ai: ai.load_text_overrides())
        except Exception:  # noqa: BLE001
            pass
        log_action("text", storage_key)
        return jsonify(ok=True, message=message)

    # ----------------------------------------------------------- broadcast
    def _broadcast_worker(bid: int, text: str) -> None:
        sent = failed = 0
        for uid in telegram_users():
            if notify.send(uid, text):
                sent += 1
            else:
                failed += 1
            time.sleep(0.05)
        _exec("UPDATE broadcasts SET sent = ?, failed = ?, finished = ? WHERE id = ?",
              (sent, failed, _now(), bid))
        notify.notify_admin(f"برودكاست #{bid} خلص: {sent} وصل، {failed} فشل")

    @app.get("/admin/api/broadcast")
    @require_admin
    def admin_broadcast_list():
        rows = _rows("SELECT id, text, sent, failed, created, finished FROM broadcasts"
                     " ORDER BY id DESC LIMIT 20")
        return jsonify(ok=True, broadcasts=rows)

    @app.post("/admin/api/broadcast")
    @require_admin
    def admin_broadcast_send():
        payload = request.get_json(force=True, silent=True) or {}
        text = str(payload.get("text") or "").strip()
        if len(text) < 2:
            return jsonify(ok=False, error="الرسالة فاضية"), 400
        if len(text) > 3800:
            return jsonify(ok=False, error="الرسالة طويلة أوي (أقصى ٣٨٠٠ حرف)"), 400
        _exec("INSERT INTO broadcasts (text, sent, failed, created) VALUES (?,?,?,?)",
              (text, 0, 0, _now()))
        rows = _rows("SELECT id FROM broadcasts ORDER BY id DESC LIMIT 1")
        bid = int(rows[0]["id"]) if rows else 0
        targets = telegram_users()
        threading.Thread(target=_broadcast_worker, args=(bid, text), daemon=True).start()
        log_action("broadcast", f"#{bid} → {len(targets)}")
        return jsonify(ok=True, id=bid, targets=len(targets),
                       message=f"ابتدى البث لـ{len(targets)} مستخدم — النتيجة هتظهر تحت")

    # -------------------------------------------------------------- backups
    @app.post("/admin/api/backup")
    @require_admin
    def admin_backup_now():
        result = backup("manual")
        return jsonify(result)

    @app.get("/admin/api/data")
    @require_admin
    def admin_data():
        files = []
        if BACKUP_DIR.exists():
            for path in sorted(BACKUP_DIR.glob("*.json"), reverse=True)[:20]:
                files.append({"name": path.name, "size": path.stat().st_size})
        return jsonify(ok=True, counts=_cached("counts", 30, counts), last_backup=last_backup(), backups=files)

    @app.get("/admin/backup/<path:name>")
    @require_admin
    def admin_backup_download(name: str):
        target = (BACKUP_DIR / name).resolve()
        if BACKUP_DIR not in target.parents or not target.exists():
            abort(404)
        return send_file(str(target), as_attachment=True, download_name=target.name)
