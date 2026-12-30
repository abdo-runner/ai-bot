"""صحة المزوّدين — cooldown بيعيش بعد الريستارت، بدون أي نداءات استكشاف.

الفكرة: مفيش فحص دوري بياكل من الحد اليومي. الحالة بتتحدّث من الترافيك الحقيقي:
- مزوّد رد بنجاح → يتصفّر ويبقى في المقدمة.
- مزوّد رجّع 429/402/5xx → cooldown متزايد (١٠ دقايق → ٣٠ → ساعتين).
- الحالة في قاعدة البيانات، فالترتيب بيفضل صح بعد أي ريستارت أو ديبلوي.
"""
from __future__ import annotations

import threading
import time

import db_local

_LOCK = threading.Lock()
_READY = {"ok": False}

COOLDOWN_STEPS = (600, 1800, 7200)  # ١٠ د → ٣٠ د → ساعتين


def _conn():
    conn = db_local.connect()
    if not _READY["ok"]:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS provider_health ("
            "name TEXT PRIMARY KEY, fails INTEGER DEFAULT 0, "
            "cooldown_until REAL DEFAULT 0, last_ok REAL DEFAULT 0, "
            "last_error TEXT DEFAULT '', updated REAL DEFAULT 0)")
        conn.commit()
        _READY["ok"] = True
    return conn


def _row(name: str) -> dict:
    try:
        conn = _conn()
        cur = conn.execute(
            "SELECT name, fails, cooldown_until, last_ok, last_error FROM provider_health WHERE name = ?",
            (name,))
        row = cur.fetchone()
        conn.close()
        if row is None:
            return {"name": name, "fails": 0, "cooldown_until": 0.0, "last_ok": 0.0, "last_error": ""}
        return {"name": row[0], "fails": int(row[1] or 0), "cooldown_until": float(row[2] or 0),
                "last_ok": float(row[3] or 0), "last_error": row[4] or ""}
    except Exception:  # noqa: BLE001
        return {"name": name, "fails": 0, "cooldown_until": 0.0, "last_ok": 0.0, "last_error": ""}


def cooldown_left(name: str) -> float:
    """كام ثانية فاضلة في الـcooldown (0 = جاهز)."""
    return max(0.0, _row(name)["cooldown_until"] - time.time())


def note_ok(name: str) -> None:
    try:
        with _LOCK:
            conn = _conn()
            conn.execute(
                "INSERT INTO provider_health (name, fails, cooldown_until, last_ok, last_error, updated) "
                "VALUES (?, 0, 0, ?, '', ?) "
                "ON CONFLICT(name) DO UPDATE SET fails = 0, cooldown_until = 0, last_ok = ?, last_error = '', updated = ?",
                (name, time.time(), time.time(), time.time(), time.time()))
            conn.commit()
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def note_fail(name: str, message: str) -> None:
    """فشل → cooldown متزايد حسب عدد المرات."""
    low = (message or "").lower()
    soft = any(k in low for k in ("429", "402", "quota", "limit", "503", "502", "timeout", "timed out"))
    try:
        with _LOCK:
            row = _row(name)
            fails = row["fails"] + 1
            step = COOLDOWN_STEPS[min(fails - 1, len(COOLDOWN_STEPS) - 1)]
            until = time.time() + (step if soft else 120)
            conn = _conn()
            conn.execute(
                "INSERT INTO provider_health (name, fails, cooldown_until, last_ok, last_error, updated) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET fails = ?, cooldown_until = ?, last_error = ?, updated = ?",
                (name, fails, until, row["last_ok"], (message or "")[:200], time.time(),
                 fails, until, (message or "")[:200], time.time()))
            conn.commit()
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def order(names: list[str]) -> list[str]:
    """ترتيب ديناميكي: الجاهز الأول، وبعده اللي نجح آخر مرة، واللي في cooldown آخر."""
    now = time.time()
    scored = []
    for index, name in enumerate(names):
        row = _row(name)
        cooling = 1 if row["cooldown_until"] > now else 0
        scored.append((cooling, -row["last_ok"], row["fails"], index, name))
    scored.sort()
    return [item[-1] for item in scored]


def snapshot() -> list[dict]:
    """للّوحة/التقرير: كل مزوّد وحالته."""
    try:
        conn = _conn()
        cur = conn.execute(
            "SELECT name, fails, cooldown_until, last_ok, last_error FROM provider_health ORDER BY name")
        rows = cur.fetchall()
        conn.close()
        now = time.time()
        return [{"name": r[0], "fails": int(r[1] or 0),
                 "cooling_for": max(0, int(float(r[2] or 0) - now)),
                 "last_ok_ago": int(now - float(r[3] or 0)) if r[3] else None,
                 "last_error": (r[4] or "")[:120]} for r in rows]
    except Exception:  # noqa: BLE001
        return []
