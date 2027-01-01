"""ZakAI money + memory: الدفع اليدوي بمراجعة الأدمن، وذاكرة كل قناة طويلة المدى."""
from __future__ import annotations

import json
import os
import time

import accounts

_TABLES = {"ok": False}

METHODS = ("vodafone_cash", "binance", "paypal")

METHOD_LABELS = {
    "vodafone_cash": "فودافون كاش",
    "binance": "بينانس",
    "paypal": "باي بال",
}

# فودافون كاش مفعّل دلوقتي بس. الباقي جاهز ومقفول لحد ما عبدو يفتحه من اللوحة.
DEFAULT_PAY = {
    "methods": {
        "vodafone_cash": {"enabled": True, "value": "01112913974"},
        "binance": {"enabled": False, "value": ""},
        "paypal": {"enabled": False, "value": ""},
    }
}


def _db():
    conn = accounts._db()
    if conn is None:
        return None
    if not _TABLES["ok"]:
        for sql in (
            "CREATE TABLE IF NOT EXISTS payments (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " email TEXT, tg_id TEXT, amount_usd REAL, currency TEXT, method TEXT,"
            " sender_ref TEXT, photo_file_id TEXT, photo_path TEXT, method_label TEXT,"
            " status TEXT DEFAULT 'pending', created TEXT, decided_at TEXT, note TEXT)",
            "CREATE TABLE IF NOT EXISTS channel_memory (channel_id INTEGER, key TEXT,"
            " value TEXT, updated_at TEXT, UNIQUE (channel_id, key))",
            "CREATE TABLE IF NOT EXISTS channel_events (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " channel_id INTEGER, kind TEXT, detail TEXT, created TEXT)",
        ):
            accounts._exec(conn, sql)
        # ترقية آمنة تتكرر من غير ضرر: عمودين زادوا بعد أول نسخة من الجدول.
        cols = {row.get("name") for row in accounts._rows(conn, "PRAGMA table_info(payments)")}
        for name, decl in (("photo_path", "TEXT"), ("method_label", "TEXT"),
                           ("points", "INTEGER DEFAULT 0")):
            if name not in cols:
                accounts._exec(conn, f"ALTER TABLE payments ADD COLUMN {name} {decl}")
        _TABLES["ok"] = True
    return conn


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ------------------------------------------------------------------ payments
def request_payment(email: str, tg_id: int | str, amount_usd: float = 2,
                    currency: str = "USD", method: str = "", sender_ref: str = "",
                    photo_file_id: str = "", photo_path: str = "",
                    points: int = 0) -> int | None:
    conn = _db()
    if conn is None:
        return None
    accounts._exec(conn,
                   "INSERT INTO payments (email, tg_id, amount_usd, currency, method,"
                   " sender_ref, photo_file_id, photo_path, status, created, points)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (email, str(tg_id), float(amount_usd), currency, method, sender_ref,
                    photo_file_id, photo_path, "pending", _now(), int(points or 0)))
    rows = accounts._rows(conn, "SELECT id FROM payments WHERE email = ? ORDER BY id DESC LIMIT 1",
                          (email,))
    return int(rows[0]["id"]) if rows else None


def latest_pending(email: str) -> dict | None:
    """آخر دفعة معلّقة لنفس الحساب — عشان صورة التحويل تروح على الدفعة الصح بسعرها."""
    conn = _db()
    if conn is None:
        return None
    rows = accounts._rows(
        conn,
        "SELECT id, amount_usd, currency, points FROM payments"
        " WHERE email = ? AND status = 'pending' ORDER BY id DESC LIMIT 1", (email,))
    return rows[0] if rows else None


def attach_photo(payment_id: int, photo_file_id: str | None = None,
                 sender_ref: str | None = None, photo_path: str | None = None) -> bool:
    """بيحدّث الحقول اللي اتبعتت بس — الباقي بيفضل زي ما هو."""
    conn = _db()
    if conn is None:
        return False
    sets, params = [], []
    if photo_file_id is not None:
        sets.append("photo_file_id = ?")
        params.append(photo_file_id)
    if sender_ref is not None:
        sets.append("sender_ref = ?")
        params.append(sender_ref)
    if photo_path is not None:
        sets.append("photo_path = ?")
        params.append(photo_path)
    if not sets:
        return False
    params.append(int(payment_id))
    return accounts._exec(conn, f"UPDATE payments SET {', '.join(sets)} WHERE id = ?",
                          tuple(params))


def pending_payment(email: str) -> dict | None:
    conn = _db()
    if conn is None:
        return None
    rows = accounts._rows(conn, "SELECT * FROM payments WHERE email = ? AND status = 'pending'"
                                " ORDER BY id DESC LIMIT 1", (email,))
    return rows[0] if rows else None


def payment(payment_id: int) -> dict | None:
    conn = _db()
    if conn is None:
        return None
    rows = accounts._rows(conn, "SELECT * FROM payments WHERE id = ?", (int(payment_id),))
    return rows[0] if rows else None


LAST_ERROR = ""


def points_for(amount_usd) -> int:
    """نقاط الدفعة من سعر النقطة في شاشة النقاط (افتراضي 0.3 دولار للنقطة)."""
    price = 0.3
    try:
        import points_core as _pts  # noqa: PLC0415
        price = float((_pts.config() or {}).get("point_price") or 0.3)
    except Exception:  # noqa: BLE001
        price = 0.3
    if price <= 0:
        price = 0.3
    try:
        amount = float(amount_usd or 0)
    except (TypeError, ValueError):
        amount = 0.0
    if amount <= 0:
        return 0
    return int(round(amount / price))


def decide(payment_id: int, approve: bool, note: str = "") -> dict | None:
    """قرار الأدمن بس. مفيش أي تأكيد تلقائي."""
    conn = _db()
    if conn is None:
        return None
    row = payment(payment_id)
    if not row or row.get("status") != "pending":
        return None
    global LAST_ERROR
    LAST_ERROR = ""
    points = int(row.get("points") or 0)
    if approve and points <= 0:
        points = points_for(row.get("amount_usd"))
        if points <= 0:
            LAST_ERROR = ("الدفعة دي من غير نقاط — حدّد عدد النقاط أو مبلغ صحيح قبل التأكيد"
                          " (سعر النقطة في شاشة النقاط)")
            return None
        accounts._exec(conn, "UPDATE payments SET points = ? WHERE id = ?", (points, int(payment_id)))
    status = "approved" if approve else "rejected"
    accounts._exec(conn, "UPDATE payments SET status = ?, decided_at = ?, note = ? WHERE id = ?",
                   (status, _now(), note, int(payment_id)))
    if approve and row.get("email"):
        accounts.unlock(row["email"])
    return payment(payment_id)


def stats() -> dict:
    conn = _db()
    if conn is None:
        return {"users": 0, "pending": 0, "approved": 0, "rejected": 0, "total_usd": 0.0,
                "channels": 0}
    q = lambda sql, p=(): (accounts._rows(conn, sql, p) or [{"n": 0}])[0]["n"]  # noqa: E731
    total = accounts._rows(conn,
                           "SELECT COALESCE(SUM(amount_usd),0) AS s FROM payments"
                           " WHERE status = 'approved'") or [{"s": 0}]
    return {
        # المستخدمون الحقيقيون في point_wallets — جدول accounts قديم وبيرجّع صفر.
        "users": q("SELECT COUNT(*) AS n FROM point_wallets"),
        "pending": q("SELECT COUNT(*) AS n FROM payments WHERE status = 'pending'"),
        "approved": q("SELECT COUNT(*) AS n FROM payments WHERE status = 'approved'"),
        "rejected": q("SELECT COUNT(*) AS n FROM payments WHERE status = 'rejected'"),
        "total_usd": float(total[0]["s"] or 0),
        "channels": q("SELECT COUNT(*) AS n FROM channels"),
    }


def user_rows(limit: int = 15) -> list:
    conn = _db()
    if conn is None:
        return []
    wallets = accounts._rows(
        conn,
        "SELECT tg_id AS email, balance FROM point_wallets ORDER BY balance DESC, tg_id ASC LIMIT ?",
        (int(limit),)) or []
    if wallets:
        return [{"email": "tg" + str(w["tg_id"]) + "@telegram", "plan": "free",
                 "unlocked_at": "", "channels": 0, "videos": 0,
                 "balance": int(w.get("balance") or 0)} for w in wallets]
    return accounts._rows(
        conn,
        "SELECT a.email, a.plan, a.unlocked_at,"
        " (SELECT COUNT(*) FROM channels c WHERE c.email = a.email) AS channels,"
        " (SELECT COUNT(*) FROM video_runs v JOIN channels c2 ON c2.id = v.channel_id"
        "  WHERE c2.email = a.email) AS videos"
        " FROM accounts a ORDER BY a.created DESC LIMIT ?", (int(limit),))


# -------------------------------------------------------------------- memory
def remember(channel_id: int, key: str, value: str) -> None:
    """ذاكرة القناة طويلة المدى: نوع المحتوى، الستايل، الصوت، المواعيد، أي اتفاق."""
    conn = _db()
    if conn is None or not channel_id or not key:
        return
    if accounts._rows(conn, "SELECT 1 FROM channel_memory WHERE channel_id = ? AND key = ?",
                      (int(channel_id), key)):
        accounts._exec(conn, "UPDATE channel_memory SET value = ?, updated_at = ?"
                             " WHERE channel_id = ? AND key = ?",
                       (str(value)[:2000], _now(), int(channel_id), key))
    else:
        accounts._exec(conn, "INSERT INTO channel_memory (channel_id, key, value, updated_at)"
                             " VALUES (?,?,?,?)",
                       (int(channel_id), key, str(value)[:2000], _now()))


def memory(channel_id: int) -> dict:
    conn = _db()
    if conn is None:
        return {}
    rows = accounts._rows(conn, "SELECT key, value FROM channel_memory WHERE channel_id = ?",
                          (int(channel_id),))
    return {r["key"]: r["value"] for r in rows}


def context_block(channel_id: int) -> str:
    """نص جاهز يتحط في أي برومبت عشان البوت يفتكر الشغل القديم."""
    data = memory(channel_id)
    if not data:
        return ""
    labels = {"content_type": "نوع المحتوى", "style": "الستايل", "voice": "الصوت",
              "schedule": "المواعيد", "notes": "اتفاقات", "audience": "الجمهور"}
    lines = [f"- {labels.get(k, k)}: {v}" for k, v in data.items()]
    return "ذاكرة القناة:\n" + "\n".join(lines)


def log_event(channel_id: int, kind: str, detail: str = "") -> None:
    conn = _db()
    if conn is None:
        return
    accounts._exec(conn, "INSERT INTO channel_events (channel_id, kind, detail, created)"
                         " VALUES (?,?,?,?)", (int(channel_id), kind, detail[:500], _now()))


def recent_events(channel_id: int, limit: int = 5) -> list:
    conn = _db()
    if conn is None:
        return []
    return accounts._rows(conn, "SELECT kind, detail, created FROM channel_events"
                                " WHERE channel_id = ? ORDER BY id DESC LIMIT ?",
                          (int(channel_id), int(limit)))


# --------------------------------------------------------------- pay methods
def pay_config() -> dict:
    """طرق الدفع من config:pay — fallback للافتراضي لو المفتاح مش موجود."""
    cfg = json.loads(json.dumps(DEFAULT_PAY))
    conn = _db()
    if conn is not None:
        rows = accounts._rows(conn, "SELECT value FROM key_values WHERE key = 'config:pay'")
        if rows:
            try:
                saved = json.loads(rows[0]["value"])
                if isinstance(saved, dict) and isinstance(saved.get("methods"), dict):
                    for name, item in saved["methods"].items():
                        if isinstance(item, dict):
                            cfg["methods"][name] = {
                                "enabled": bool(item.get("enabled")),
                                "value": str(item.get("value") or "")[:200],
                            }
            except Exception:  # noqa: BLE001
                pass
    return cfg


def enabled_methods() -> list:
    cfg = pay_config()
    return [(name, cfg["methods"][name]) for name in METHODS
            if cfg["methods"].get(name, {}).get("enabled")]


def set_pay_method(name: str, value: str | None = None, enabled: bool | None = None) -> bool:
    conn = _db()
    if conn is None or name not in METHODS:
        return False
    cfg = pay_config()
    item = cfg["methods"].setdefault(name, {"enabled": False, "value": ""})
    if value is not None:
        item["value"] = str(value)[:200]
    if enabled is not None:
        item["enabled"] = bool(enabled)
    payload = json.dumps(cfg, ensure_ascii=False)
    if accounts._rows(conn, "SELECT value FROM key_values WHERE key = 'config:pay'"):
        accounts._exec(conn, "UPDATE key_values SET value = ? WHERE key = 'config:pay'", (payload,))
    else:
        accounts._exec(conn, "INSERT INTO key_values (key, value) VALUES ('config:pay', ?)", (payload,))
    return True


def methods_text() -> str:
    rows = enabled_methods()
    if not rows:
        return "طرق الدفع هتتظبط قريب. ابعتلنا وإحنا نرتب معاك."
    lines = ["طرق الدفع:"]
    for name, item in rows:
        val = (item.get("value") or "").strip()
        lines.append(f"• {METHOD_LABELS.get(name, name)}" + (f" — {val}" if val else " — (الرقم هيوصلك في رسالة)"))
    lines.append("بعد ما تحوّل، ابعت هنا صورة التحويل + الرقم أو العنوان اللي حوّلت منه.")
    return "\n".join(lines)


def json_dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)
