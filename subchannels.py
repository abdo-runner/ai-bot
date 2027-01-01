"""قنوات الاشتراك الإجباري — بتتضاف من لوحة الأدمن والبوت لازم يكون مشرف فيها.

التخزين في key_values تحت config:subchannels، ومفيش أي تفعيل تلقائي:
الإضافة بتتأكد من تليجرام إن البوت مشرف في القناة الأول، وبعدها بتتحفظ.
"""
from __future__ import annotations

import json

import accounts

KV_KEY = "config:subchannels"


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
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("id")]


def _save(items: list[dict]) -> bool:
    conn = _db()
    if conn is None:
        return False
    return bool(accounts._exec(
        conn,
        "INSERT INTO key_values (key, value) VALUES (?,?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (KV_KEY, json.dumps(items, ensure_ascii=False))))


def add(chat_id: str, title: str = "") -> dict:
    cid = str(chat_id).strip()
    items = [item for item in list_all() if str(item.get("id")) != cid]
    items.append({"id": cid, "title": title or cid})
    _save(items)
    return {"channels": items}


def remove(chat_id: str) -> dict:
    cid = str(chat_id).strip()
    items = [item for item in list_all() if str(item.get("id")) != cid]
    _save(items)
    return {"channels": items}
