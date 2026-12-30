"""سجل الـjobs في Turso — مصدر الحقيقة للطابور، بيعيش بعد أي ريستارت أو ديبلوي.

الجدول: bot_jobs(id, tg_id, kind, params, status, created_at, started_at,
             finished_at, error, attempts, updated_at)
status: pending | running | done | error

كل الدوال بتاكل الأخطاء وبترجّع None/False عشان ما توقعش البوت أبدًا.
"""
import json
import os
import threading
import time

_TABLE = {"ok": False}
_LOCK = threading.Lock()
DIAG = {"last_error": "", "connects": 0, "writes": 0, "read_errors": 0}

_CREATE = ("CREATE TABLE IF NOT EXISTS bot_jobs ("
           "id TEXT PRIMARY KEY, tg_id TEXT, kind TEXT, params TEXT, status TEXT,"
           " created_at INTEGER, started_at INTEGER, finished_at INTEGER,"
           " error TEXT, attempts INTEGER DEFAULT 0, updated_at INTEGER)")

_WRITABLE = ("tg_id", "kind", "params", "status", "started_at", "finished_at",
             "error", "attempts")


def _connect():
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    if not url:
        DIAG["last_error"] = "TURSO_DATABASE_URL فاضي"
        return None
    try:
        import libsql_experimental as libsql
        conn = libsql.connect(url, auth_token=os.environ.get("TURSO_AUTH_TOKEN", "").strip())
        DIAG["connects"] += 1
    except Exception as exc:  # noqa: BLE001
        DIAG["last_error"] = "connect: " + type(exc).__name__ + ": " + str(exc)[:160]
        return None
    if not _TABLE["ok"]:
        try:
            conn.execute(_CREATE)
            conn.commit()
            _TABLE["ok"] = True
        except Exception as exc:  # noqa: BLE001
            DIAG["last_error"] = "create: " + type(exc).__name__ + ": " + str(exc)[:160]
            return None
    return conn


def _params_text(params) -> str:
    try:
        return json.dumps(params or {}, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return "{}"


def open_job(job_id: str, kind: str, tg_id=None, params=None, status: str = "pending") -> bool:
    """بيسجل job جديد. بيرجّع True لو اتكتب في الداتابيز."""
    conn = _connect()
    if conn is None or not job_id:
        return False
    now = int(time.time())
    try:
        with _LOCK:
            conn.execute(
                "INSERT OR REPLACE INTO bot_jobs (id, tg_id, kind, params, status, created_at,"
                " started_at, finished_at, error, attempts, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, 0, ?)",
                (str(job_id), str(tg_id or ""), str(kind or ""), _params_text(params),
                 status, now, now))
            conn.commit()
            DIAG["writes"] += 1
        return True
    except Exception as exc:  # noqa: BLE001
        DIAG["last_error"] = "open_job: " + type(exc).__name__ + ": " + str(exc)[:160]
        return False


def patch(job_id: str, **fields) -> bool:
    """بيحدّث حقول مسموح بيها بس. attempts مش بيتكتب من هنا — استخدم start()."""
    conn = _connect()
    if conn is None or not job_id:
        return False
    sets, vals = [], []
    for key, value in fields.items():
        if key not in _WRITABLE or key == "attempts":
            continue
        sets.append(f"{key} = ?")
        vals.append(value if key != "params" else _params_text(value))
    if not sets:
        return False
    sets.append("updated_at = ?")
    vals.append(int(time.time()))
    vals.append(str(job_id))
    try:
        with _LOCK:
            conn.execute("UPDATE bot_jobs SET " + ", ".join(sets) + " WHERE id = ?", tuple(vals))
            conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False


def start(job_id: str) -> bool:
    """الجوب بدأ فعلًا: status=running و attempts + 1."""
    conn = _connect()
    if conn is None or not job_id:
        return False
    now = int(time.time())
    try:
        with _LOCK:
            conn.execute("UPDATE bot_jobs SET status = 'running', started_at = ?,"
                         " attempts = COALESCE(attempts, 0) + 1, updated_at = ? WHERE id = ?",
                         (now, now, str(job_id)))
            conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False


def finish(job_id: str, status: str = "done", error: str = "") -> bool:
    conn = _connect()
    if conn is None or not job_id:
        return False
    now = int(time.time())
    try:
        with _LOCK:
            conn.execute("UPDATE bot_jobs SET status = ?, finished_at = ?, error = ?, updated_at = ?"
                         " WHERE id = ?",
                         (status, now, (error or "")[:500], now, str(job_id)))
            conn.commit()
        return True
    except Exception:  # noqa: BLE001
        return False


def _rows(cursor) -> list:
    out = []
    try:
        rows = cursor.fetchall()
    except Exception:  # noqa: BLE001
        return out
    for row in rows:
        if isinstance(row, (list, tuple)):
            item = dict(zip(("id", "tg_id", "kind", "params", "status", "created_at",
                             "started_at", "finished_at", "error", "attempts"), row))
        else:
            item = dict(row)
        try:
            item["params"] = json.loads(item.get("params") or "{}")
        except Exception:  # noqa: BLE001
            item["params"] = {}
        out.append(item)
    return out


def unfinished() -> list:
    """كل الـjobs اللي كانت pending أو running وقت الريستارت."""
    conn = _connect()
    if conn is None:
        return []
    try:
        cur = conn.execute("SELECT id, tg_id, kind, params, status, created_at,"
                           " started_at, finished_at, error, attempts FROM bot_jobs"
                           " WHERE status IN ('pending', 'running') ORDER BY created_at")
        return _rows(cur)
    except Exception:  # noqa: BLE001
        return []


def recent(limit: int = 20) -> list:
    conn = _connect()
    if conn is None:
        return []
    try:
        cur = conn.execute("SELECT id, tg_id, kind, params, status, created_at,"
                           " started_at, finished_at, error, attempts FROM bot_jobs"
                           " ORDER BY created_at DESC LIMIT ?", (int(limit),))
        return _rows(cur)
    except Exception as exc:  # noqa: BLE001
        DIAG["read_errors"] += 1
        DIAG["last_error"] = "recent: " + type(exc).__name__ + ": " + str(exc)[:160]
        return []


def get(job_id: str) -> dict:
    conn = _connect()
    if conn is None:
        return {}
    try:
        cur = conn.execute("SELECT id, tg_id, kind, params, status, created_at,"
                           " started_at, finished_at, error, attempts FROM bot_jobs WHERE id = ?",
                           (str(job_id),))
        rows = _rows(cur)
        return rows[0] if rows else {}
    except Exception:  # noqa: BLE001
        return {}


def diag() -> dict:
    """حالة الاتصال بالداتابيز — للتشخيص بس."""
    return {"table_ok": _TABLE["ok"], "url_len": len(os.environ.get("TURSO_DATABASE_URL", "").strip()),
            "token_len": len(os.environ.get("TURSO_AUTH_TOKEN", "").strip()),
            "connects": DIAG["connects"], "writes": DIAG["writes"],
            "read_errors": DIAG["read_errors"], "last_error": DIAG["last_error"]}
