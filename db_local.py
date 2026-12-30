"""طبقة تخزين واحدة: Turso لو موجود، وإلا SQLite محلي تلقائي.

كل موديول في البوت كان بيفتح اتصاله بنفسه وبيرجع None لو `TURSO_DATABASE_URL`
فاضي — يعني الحزمة ماكانتش تشتغل من غير حساب Turso. هنا بقى فيه مسار واحد:
لو فيه URL نستخدم libsql، ولو مفيش نفتح ملف SQLite جنب الكود ونشتغل عادي.

المتغيرات:
  TURSO_DATABASE_URL   رابط قاعدة Turso (اختياري)
  TURSO_AUTH_TOKEN     توكن Turso (اختياري)
  LOCAL_DB_PATH        مسار ملف SQLite لو مفيش Turso
                       (افتراضي: data/zakai.db جنب الكود)
"""
from __future__ import annotations

import os
import sqlite3
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
_lock = threading.Lock()
_state = {"mode": "", "path": "", "error": ""}


def local_path() -> str:
    """مسار ملف SQLite المحلي — جنب الكود، مش في /workspace."""
    p = os.environ.get("LOCAL_DB_PATH", "").strip()
    if not p:
        p = os.path.join(_HERE, "data", "zakai.db")
    folder = os.path.dirname(os.path.abspath(p))
    if folder:
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
    return p


def mode() -> str:
    """'turso' أو 'sqlite' — للعرض في /stats وverify.py."""
    return _state["mode"] or ("turso" if os.environ.get("TURSO_DATABASE_URL", "").strip() else "sqlite")


def connect():
    """اتصال جاهز للاستخدام: نفس الواجهة (execute/commit/close) في الحالتين."""
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    if url:
        try:
            import libsql_experimental as libsql  # noqa: PLC0415

            conn = libsql.connect(url, auth_token=os.environ.get("TURSO_AUTH_TOKEN", "").strip())
            _state.update(mode="turso", path=url, error="")
            return conn
        except Exception as exc:  # noqa: BLE001
            # Turso بايظ أو المكتبة مش متسطبة: منقعش — نكمل على SQLite.
            _state["error"] = f"turso: {type(exc).__name__}: {exc}"[:200]
    with _lock:
        path = local_path()
        conn = sqlite3.connect(path, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        _state.update(mode="sqlite", path=path)
    return conn


def status() -> dict:
    """حالة التخزين للتشخيص."""
    return {"mode": mode(), "path": _state["path"] or local_path(),
            "error": _state["error"]}
