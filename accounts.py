"""ZakAI accounts: multi-channel, encrypted channel credentials, daily video limits.

كل حاجة هنا بتتخزن في Turso. الباسوردات مشفّرة AES-256-GCM ومفتاحها مش في الداتابيز.

الجداول:
  accounts         (email PK, plan, referral_code, unlocked_at, created)
  channels         (id PK, email, platform, name, url, content_type, country, notes,
                    slot_hour, status, first_published_at, created)
  channel_secrets  (channel_id PK, cipher, nonce, tag, alg, updated_at)
  referrals        (owner_email, referred_email, created)  UNIQUE(owner_email, referred_email)
  video_runs       (channel_id, day, count)                UNIQUE(channel_id, day)

المفاتيح في KeyValue:
  config:prices    -> {"usd_base": 2, "updated": "2026-12-29", "rates": {"EGP": 53.88, ...}}
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

PLATFORMS = ("youtube", "facebook", "instagram", "tiktok", "telegram", "x")

DEFAULT_PLANS = {
    "default_per_day": 1,        # فيديو واحد في اليوم افتراضيًا
    "per_referral_step": 10,     # كل ١٠ إحالات = فيديو زيادة
    "max_per_day": 0,            # 0 = بلا سقف — الإحالات بتزود الفيديوهات من غير حد
    "second_channel_usd": 2,     # القناة التانية بفلوس بس — مفيش إحالات
    "second_channel_referrals": 0,
}

# أسعار ثابتة (مش لحظية) — بتتحدّث من غير ديبلوي عن طريق config:prices.
PRICE_SEED = {
    "usd_base": 2,
    "updated": "2026-12-29",
    "source": "open.er-api.com",
    "rates": {
        "EGP": 53.88, "SAR": 3.75, "AED": 3.6725, "MAD": 10.26, "DZD": 140.03,
        "TND": 3.12, "JOD": 0.709, "KWD": 0.312, "QAR": 3.64, "IQD": 1512.81,
        "LYD": 6.53, "SDG": 454.06, "YER": 236.78, "OMR": 0.384, "BHD": 0.376,
        "TRY": 51.66, "PKR": 276.68, "INR": 93.53, "IDR": 18461.91,
        "NGN": 1396.69, "KES": 130.14,
    },
    "zero_decimal": ["IQD", "IDR", "LBP", "YER", "SDG", "NGN"],
}

COUNTRY_CURRENCY = {
    "EG": "EGP", "SA": "SAR", "AE": "AED", "MA": "MAD", "DZ": "DZD", "TN": "TND",
    "JO": "JOD", "KW": "KWD", "QA": "QAR", "IQ": "IQD", "LY": "LYD", "SD": "SDG",
    "YE": "YER", "OM": "OMR", "BH": "BHD", "TR": "TRY", "PK": "PKR", "IN": "INR",
    "ID": "IDR", "NG": "NGN", "KE": "KES", "US": "USD",
}

CURRENCY_SYMBOL = {
    "EGP": "ج.م", "SAR": "ر.س", "AED": "د.إ", "MAD": "د.م", "DZD": "د.ج", "TND": "د.ت",
    "JOD": "د.أ", "KWD": "د.ك", "QAR": "ر.ق", "IQD": "د.ع", "LYD": "د.ل", "SDG": "ج.س",
    "YER": "ر.ي", "OMR": "ر.ع", "BHD": "د.ب", "TRY": "TL", "PKR": "₨", "INR": "₹",
    "IDR": "Rp", "NGN": "₦", "KES": "KSh", "USD": "$",
}

_TABLES = {"ok": False}


# ---------------------------------------------------------------- connection
def _connect():
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    if not url:
        return None
    try:
        import libsql_experimental as libsql  # noqa: PLC0415
        return libsql.connect(url, auth_token=os.environ.get("TURSO_AUTH_TOKEN", "").strip())
    except Exception:  # noqa: BLE001
        return None


def _db():
    conn = _connect()
    if conn is None:
        return None
    if not _TABLES["ok"]:
        try:
            _ensure_tables(conn)
        except Exception:  # noqa: BLE001
            return None
    return conn


DDL = (
    "CREATE TABLE IF NOT EXISTS accounts (email TEXT PRIMARY KEY, plan TEXT,"
    " referral_code TEXT, unlocked_at TEXT, created TEXT)",
    "CREATE TABLE IF NOT EXISTS channels (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " email TEXT NOT NULL, platform TEXT, name TEXT, url TEXT, content_type TEXT,"
    " country TEXT, notes TEXT, slot_hour INTEGER, status TEXT DEFAULT 'active',"
    " first_published_at TEXT, created TEXT)",
    "CREATE TABLE IF NOT EXISTS channel_secrets (channel_id INTEGER PRIMARY KEY,"
    " cipher TEXT, nonce TEXT, tag TEXT, alg TEXT, updated_at TEXT)",
    "CREATE TABLE IF NOT EXISTS referrals (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " owner_email TEXT, referred_email TEXT, created TEXT,"
    " UNIQUE (owner_email, referred_email))",
    "CREATE TABLE IF NOT EXISTS video_runs (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " channel_id INTEGER, day TEXT, count INTEGER DEFAULT 0,"
    " UNIQUE (channel_id, day))",
    "CREATE INDEX IF NOT EXISTS idx_channels_email ON channels (email)",
)


def _ensure_tables(conn) -> None:
    """DDL متكرر من غير ضرر — نفس الجداول اللي البوت بيستخدمها."""
    for sql in DDL:
        conn.execute(sql)
    conn.commit()
    _TABLES["ok"] = True


def _rows(conn, sql, params=()):
    try:
        cur = conn.execute(sql, params)
        rows = cur.fetchall()
        cols = [d[0] for d in (cur.description or [])]
        return [dict(zip(cols, r)) for r in rows]
    except Exception:  # noqa: BLE001
        return []


def _exec(conn, sql, params=()):
    try:
        conn.execute(sql, params)
        conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


# ------------------------------------------------------------------- crypto
def _master_key() -> bytes:
    raw = os.environ.get("CHANNEL_KEY", "").strip()
    if raw:
        try:
            key = base64.b64decode(raw)
            if len(key) == 32:
                return key
        except Exception:  # noqa: BLE001
            pass
    seed = (os.environ.get("SETUP_KEY", "") or "zakai-local").encode()
    return hashlib.scrypt(seed, salt=b"zakai-channel-secrets-v1", n=2 ** 14, r=8, p=1, dklen=32)


def _xor_stream(key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < len(data):
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(a ^ b for a, b in zip(data, out[: len(data)]))


def encrypt(plain: str) -> dict:
    """يرجّع dict جاهز للتخزين. AES-256-GCM لو المكتبة موجودة، وإلا HMAC-stream + MAC."""
    if not plain:
        return {}
    nonce = secrets.token_bytes(12)
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415
        ct = AESGCM(_master_key()).encrypt(nonce, plain.encode(), b"zakai-channel")
        tag = ct[-16:]
        body = ct[:-16]
        alg = "aes-256-gcm"
    except Exception:  # noqa: BLE001
        key = _master_key()
        enc_key = hmac.new(key, b"enc", hashlib.sha256).digest()
        mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
        body = _xor_stream(enc_key, nonce, plain.encode())
        tag = hmac.new(mac_key, nonce + body, hashlib.sha256).digest()[:16]
        alg = "hmac-ctr-sha256"
    return {
        "cipher": base64.b64encode(body).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "tag": base64.b64encode(tag).decode(),
        "alg": alg,
    }


def decrypt(rec: dict) -> str:
    if not rec or not rec.get("cipher"):
        return ""
    body = base64.b64decode(rec["cipher"])
    nonce = base64.b64decode(rec["nonce"])
    tag = base64.b64decode(rec["tag"])
    if rec.get("alg") == "aes-256-gcm":
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415
        return AESGCM(_master_key()).decrypt(nonce, body + tag, b"zakai-channel").decode()
    key = _master_key()
    enc_key = hmac.new(key, b"enc", hashlib.sha256).digest()
    mac_key = hmac.new(key, b"mac", hashlib.sha256).digest()
    want = hmac.new(mac_key, nonce + body, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(want, tag):
        raise ValueError("bad tag")
    return _xor_stream(enc_key, nonce, body).decode()


# ----------------------------------------------------------------- accounts
def account(email: str) -> dict:
    conn = _db()
    if conn is None or not email:
        return {"email": email, "plan": "free", "referral_code": "", "unlocked_at": ""}
    rows = _rows(conn, "SELECT * FROM accounts WHERE email = ?", (email,))
    if rows:
        return rows[0]
    code = secrets.token_hex(3).upper()
    _exec(conn, "INSERT INTO accounts (email, plan, referral_code, created) VALUES (?,?,?,?)",
          (email, "free", code, _now()))
    return {"email": email, "plan": "free", "referral_code": code, "unlocked_at": ""}


def referral_code(email: str) -> str:
    return account(email).get("referral_code") or ""


# ----------------------------------------------------------------- channels
def channels(email: str) -> list:
    conn = _db()
    if conn is None or not email:
        return []
    return _rows(conn, "SELECT * FROM channels WHERE email = ? ORDER BY id", (email,))


def channel(channel_id: int) -> dict | None:
    conn = _db()
    if conn is None:
        return None
    rows = _rows(conn, "SELECT * FROM channels WHERE id = ?", (channel_id,))
    return rows[0] if rows else None


def add_channel(email: str, platform: str, name: str, url: str = "", content_type: str = "",
                country: str = "", notes: str = "", slot_hour: int | None = None) -> int | None:
    conn = _db()
    if conn is None or not email or not name:
        return None
    used = {int(c.get("slot_hour") or 0) for c in channels(email)}
    if slot_hour is None:
        slot_hour = next((h for h in range(24) if h not in used), len(used) % 24)
    account(email)
    _exec(conn,
          "INSERT INTO channels (email, platform, name, url, content_type, country, notes,"
          " slot_hour, status, created) VALUES (?,?,?,?,?,?,?,?,?,?)",
          (email, (platform or "youtube")[:20], name[:120], url[:300], content_type[:40],
           country[:40], notes[:1000], int(slot_hour), "active", _now()))
    rows = _rows(conn, "SELECT id FROM channels WHERE email = ? ORDER BY id DESC LIMIT 1", (email,))
    return int(rows[0]["id"]) if rows else None


def save_secret(channel_id: int, password: str) -> bool:
    conn = _db()
    if conn is None or not channel_id or not password:
        return False
    rec = encrypt(password)
    _exec(conn, "DELETE FROM channel_secrets WHERE channel_id = ?", (channel_id,))
    _exec(conn,
          "INSERT INTO channel_secrets (channel_id, cipher, nonce, tag, alg, updated_at)"
          " VALUES (?,?,?,?,?,?)",
          (channel_id, rec["cipher"], rec["nonce"], rec["tag"], rec["alg"], _now()))
    return True


def clear_secret(channel_id: int) -> bool:
    """مسح باسورد القناة نهائيًا — بأمر من صاحبها."""
    conn = _db()
    if conn is None or not channel_id:
        return False
    _exec(conn, "DELETE FROM channel_secrets WHERE channel_id = ?", (channel_id,))
    return True


def secret(channel_id: int) -> dict:
    conn = _db()
    if conn is None:
        return {}
    rows = _rows(conn, "SELECT * FROM channel_secrets WHERE channel_id = ?", (channel_id,))
    return rows[0] if rows else {}


def has_secret(channel_id: int) -> bool:
    return bool(secret(channel_id).get("cipher"))


# ---------------------------------------------------------------- referrals
def add_referral(owner_email: str, referred_email: str) -> bool:
    conn = _db()
    if conn is None or not owner_email or not referred_email:
        return False
    if owner_email.strip().lower() == referred_email.strip().lower():
        return False
    try:
        _exec(conn, "INSERT OR IGNORE INTO referrals (owner_email, referred_email, created)"
                    " VALUES (?,?,?)", (owner_email, referred_email, _now()))
        return True
    except Exception:  # noqa: BLE001
        return False


def referral_count(email: str) -> int:
    conn = _db()
    if conn is None or not email:
        return 0
    rows = _rows(conn, "SELECT COUNT(*) AS n FROM referrals WHERE owner_email = ?", (email,))
    return int(rows[0]["n"]) if rows else 0


# ------------------------------------------------------------------- limits
def plans() -> dict:
    cfg = dict(DEFAULT_PLANS)
    conn = _db()
    if conn is not None:
        rows = _rows(conn, "SELECT value FROM key_values WHERE key = 'config:plans'")
        if rows:
            try:
                saved = json.loads(rows[0]["value"])
                if isinstance(saved, dict):
                    for k in DEFAULT_PLANS:
                        if k in saved:
                            try:
                                cfg[k] = int(saved[k])
                            except (TypeError, ValueError):
                                pass
            except Exception:  # noqa: BLE001
                pass
    return cfg


def videos_per_day(email: str) -> int:
    """الافتراضي + إحالات. كل ١٠ إحالات = فيديو زيادة، ومن غير سقف."""
    cfg = plans()
    refs = referral_count(email)
    bonus = refs // max(1, int(cfg["per_referral_step"]))
    total = int(cfg["default_per_day"]) + bonus
    cap = int(cfg.get("max_per_day") or 0)
    return min(cap, total) if cap > 0 else total


def videos_used_today(email: str) -> int:
    conn = _db()
    if conn is None:
        return 0
    rows = _rows(conn, "SELECT COALESCE(SUM(v.count),0) AS n FROM video_runs v"
                       " JOIN channels c ON c.id = v.channel_id"
                       " WHERE c.email = ? AND v.day = ?", (email, _today()))
    return int(rows[0]["n"]) if rows else 0


def can_make_video(email: str) -> tuple[bool, dict]:
    per_day = videos_per_day(email)
    used = videos_used_today(email)
    return used < per_day, {"per_day": per_day, "used": used, "left": max(0, per_day - used)}


def note_video(channel_id: int) -> None:
    conn = _db()
    if conn is None or not channel_id:
        return
    day = _today()
    rows = _rows(conn, "SELECT count FROM video_runs WHERE channel_id = ? AND day = ?",
                 (channel_id, day))
    if rows:
        _exec(conn, "UPDATE video_runs SET count = count + 1 WHERE channel_id = ? AND day = ?",
              (channel_id, day))
    else:
        _exec(conn, "INSERT INTO video_runs (channel_id, day, count) VALUES (?,?,1)",
              (channel_id, day))


# --------------------------------------------------------- second channel
def second_channel_state(email: str) -> dict:
    """القناة التانية متظهرش غير لما أول قناة تخلص دورة كاملة."""
    cfg = plans()
    items = channels(email)
    done = [c for c in items if c.get("first_published_at")]
    acc = account(email)
    refs = referral_count(email)
    need = int(cfg.get("second_channel_referrals") or 0)
    unlocked = bool(acc.get("unlocked_at")) or (need > 0 and refs >= need)
    return {
        "channels": len(items),
        "completed": len(done),
        "visible": len(items) >= 1,
        "unlocked": unlocked,
        "referrals": refs,
        "need_referrals": max(0, need - refs) if need > 0 else 0,
        "usd": int(cfg["second_channel_usd"]),
    }


def mark_published(channel_id: int) -> None:
    conn = _db()
    if conn is None:
        return
    _exec(conn, "UPDATE channels SET first_published_at = ? WHERE id = ? AND"
                " (first_published_at IS NULL OR first_published_at = '')", (_now(), channel_id))


def unlock(email: str) -> None:
    conn = _db()
    if conn is None:
        return
    account(email)
    _exec(conn, "UPDATE accounts SET plan = 'extra', unlocked_at = ? WHERE email = ?",
          (_now(), email))


# ------------------------------------------------------------------- prices
def prices() -> dict:
    cfg = json.loads(json.dumps(PRICE_SEED))
    conn = _db()
    if conn is not None:
        rows = _rows(conn, "SELECT value FROM key_values WHERE key = 'config:prices'")
        if rows:
            try:
                saved = json.loads(rows[0]["value"])
                if isinstance(saved, dict):
                    cfg.update({k: v for k, v in saved.items() if k in cfg or k == "rates"})
                    if isinstance(saved.get("rates"), dict):
                        merged = dict(PRICE_SEED["rates"])
                        merged.update(saved["rates"])
                        cfg["rates"] = merged
            except Exception:  # noqa: BLE001
                pass
    return cfg


def price_for(country: str) -> dict:
    """سعر القناة التانية: الدولار دايمًا، ومعاه المحلي لو البلد معروف."""
    cfg = prices()
    usd = float(cfg.get("usd_base") or 2)
    code = COUNTRY_CURRENCY.get((country or "").strip().upper(), "")
    if not code or code == "USD":
        return {"usd": usd, "local": "", "label": f"{usd:g}$", "currency": "USD"}
    rate = float(cfg.get("rates", {}).get(code) or 0)
    if rate <= 0:
        return {"usd": usd, "local": "", "label": f"{usd:g}$", "currency": "USD"}
    amount = usd * rate
    zero = code in cfg.get("zero_decimal", [])
    amount = round(amount) if zero else round(amount * 2) / 2
    text = f"{amount:,.0f}" if zero else f"{amount:,.2f}".rstrip("0").rstrip(".")
    sym = CURRENCY_SYMBOL.get(code, code)
    return {"usd": usd, "local": text, "currency": code,
            "label": f"{usd:g}$ (≈ {text} {sym})"}


# ---------------------------------------------------------------- migration
def migrate_legacy() -> int:
    """ينقل channels:<email> القديم لجدول channels مرة واحدة."""
    conn = _db()
    if conn is None:
        return 0
    moved = 0
    rows = _rows(conn, "SELECT key, value FROM key_values WHERE key LIKE 'channels:%'")
    for row in rows:
        email = (row["key"] or "")[len("channels:"):]
        if not email or channels(email):
            continue
        try:
            data = json.loads(row["value"])
            items = data.get("items") if isinstance(data, dict) else data
        except Exception:  # noqa: BLE001
            continue
        for item in items or []:
            if not isinstance(item, dict):
                continue
            add_channel(email, item.get("platform", "youtube"), item.get("name", ""),
                        item.get("url", ""), item.get("content_type", ""),
                        item.get("country", ""), item.get("notes", ""),
                        item.get("slot_hour"))
            moved += 1
    return moved
