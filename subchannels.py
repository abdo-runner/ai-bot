"""قنوات الاشتراك الإجباري — بتتضاف من لوحة الأدمن والبوت لازم يكون مشرف فيها.

التخزين في key_values تحت config:subchannels، ومفيش أي تفعيل تلقائي:
الإضافة بتتأكد من تليجرام إن البوت مشرف في القناة الأول، وبعدها بتتحفظ.
"""
from __future__ import annotations

import json

import accounts

# نفس المفتاح اللي البوت بيقرأ منه بوابة الاشتراك في ai_bot_final2.py
KV_KEY = "config:mustjoin"


def _db():
    return accounts._db()


def list_all() -> list[dict]:
    conn = _db()
    if conn is None:
        return []
    rows = accounts._rows(conn, "SELECT value FROM key_values WHERE key = ?", (KV_KEY,))
    if not rows:
        return []
    try:
        data = json.loads(rows[0]["value"])
    except Exception:  # noqa: BLE001
        return []
    if isinstance(data, dict):
        data = data.get("channels")
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("id")]


def _save(items: list[dict]) -> bool:
    conn = _db()
    if conn is None:
        return False
    payload = json.dumps({"channels": items}, ensure_ascii=False)
    saved = bool(accounts._exec(
        conn,
        "INSERT INTO key_values (key, value) VALUES (?,?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (KV_KEY, payload)))
    # كاش البوت (٥ دقايق) بيتفضّى فورًا عشان التغيير يطبّق على طول
    try:
        import ai_bot  # noqa: PLC0415
        ai_bot.must_join_save(list(items))
    except Exception:  # noqa: BLE001
        pass
    return saved


def add(chat_id: str, title: str = "", handle: str = "") -> dict:
    cid = str(chat_id).strip()
    items = [item for item in list_all() if str(item.get("id")) != cid]
    items.append({"id": cid, "title": title or cid,
                  "handle": (handle or "").lstrip("@")})
    _save(items)
    return {"channels": items}


def remove(chat_id: str) -> dict:
    cid = str(chat_id).strip()
    items = [item for item in list_all() if str(item.get("id")) != cid]
    _save(items)
    return {"channels": items}
