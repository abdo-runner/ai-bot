"""إصلاح ذاتي للبوت: التقاط الأخطاء، تثبيت المكتبات الناقصة، وباتش من الـLLM.

الوحدة مستقلة: تركّبها على أي بوت بـ selfheal.install(app_dir, llm_fn=...).

القواعد:
- حد أقصى 3 إصلاحات في الساعة (مفيش حلقات).
- ممنوع يلمس: .env، المفاتيح، الداتابيز، ملفات الدفع.
- بوابة أمان: py_compile قبل أي كتابة + باك أب للملف الأصلي + rollback لو فشل.
"""
from __future__ import annotations

import difflib
import importlib
import linecache
import os
import py_compile
import sqlite3
import subprocess
import sys
import threading
import time
import traceback

MAX_PER_HOUR = 3
CONTEXT_LINES = 20

PROTECTED_PARTS = (
    ".env",
    "secret",
    "key_values",
    ".db",
    "sqlite",
    "commerce.py",
    "payments",
    "wallet",
)

_PIP_ALIASES = {
    "dotenv": "python-dotenv",
    "PIL": "pillow",
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
    "yaml": "pyyaml",
    "sklearn": "scikit-learn",
    "telegram": "python-telegram-bot",
    "edge_tts": "edge-tts",
    "imageio_ffmpeg": "imageio-ffmpeg",
    "dateutil": "python-dateutil",
    "google.generativeai": "google-generativeai",
}

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS selfheal_log ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, file TEXT, error TEXT,"
    " patch TEXT, result TEXT, detail TEXT)",
)

_state = {"installed": False, "app_dir": "", "llm_fn": None, "restart": False,
          "db": "", "busy": False, "exec_fn": None, "rows_fn": None}
_lock = threading.Lock()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _db() -> sqlite3.Connection | None:
    path = _state.get("db")
    if not path:
        return None
    try:
        conn = sqlite3.connect(path, timeout=5)
        conn.execute(_SCHEMA[0])
        conn.commit()
        return conn
    except Exception:  # noqa: BLE001
        return None


def record(file: str, error: str, patch: str, result: str, detail: str = "") -> None:
    exec_fn = _state.get("exec_fn")
    if exec_fn:
        try:
            exec_fn("INSERT INTO selfheal_log (created, file, error, patch, result, detail)"
                    " VALUES (?,?,?,?,?,?)",
                    (_now(), file[:200], error[:4000], patch[:8000], result[:40], detail[:4000]))
            return
        except Exception:  # noqa: BLE001
            pass
    conn = _db()
    if not conn:
        return
    try:
        conn.execute(
            "INSERT INTO selfheal_log (created, file, error, patch, result, detail)"
            " VALUES (?,?,?,?,?,?)",
            (_now(), file[:200], error[:4000], patch[:8000], result[:40], detail[:4000]),
        )
        conn.commit()
    except Exception:  # noqa: BLE001
        pass
    finally:
        conn.close()


def recent(limit: int = 20) -> list[dict]:
    rows_fn = _state.get("rows_fn")
    if rows_fn:
        try:
            return rows_fn(
                "SELECT created, file, error, result, detail FROM selfheal_log"
                " ORDER BY id DESC LIMIT ?", (limit,))
        except Exception:  # noqa: BLE001
            pass
    conn = _db()
    if not conn:
        return []
    try:
        rows = conn.execute(
            "SELECT created, file, error, result, detail FROM selfheal_log"
            " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"created": r[0], "file": r[1], "error": r[2], "result": r[3],
                 "detail": r[4]} for r in rows]
    except Exception:  # noqa: BLE001
        return []
    finally:
        conn.close()


def _count_last_hour() -> int:
    rows_fn = _state.get("rows_fn")
    if rows_fn:
        try:
            rows = rows_fn("SELECT count(*) AS n FROM selfheal_log WHERE created >= ?",
                           (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600)),))
            return int((rows[0] or {}).get("n") or 0) if rows else 0
        except Exception:  # noqa: BLE001
            pass
    conn = _db()
    if not conn:
        return 0
    try:
        row = conn.execute(
            "SELECT count(*) FROM selfheal_log WHERE created >= ?",
            (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600)),)).fetchone()
        return int(row[0] or 0)
    except Exception:  # noqa: BLE001
        return 0
    finally:
        conn.close()


def is_protected(path: str) -> bool:
    low = path.lower()
    return any(part in low for part in PROTECTED_PARTS)


def context_for(path: str, line: int) -> str:
    start = max(1, line - CONTEXT_LINES // 2)
    end = line + CONTEXT_LINES // 2
    out = []
    for num in range(start, end + 1):
        text = linecache.getline(path, num)
        if not text:
            continue
        mark = ">>" if num == line else "  "
        out.append("%s %4d| %s" % (mark, num, text.rstrip("\n")))
    return "\n".join(out)


def describe(exc_type, exc, tb) -> dict:
    """يوصف الخطأ: الملف، السطر، آخر 20 سطر حوالينه، والـtraceback."""
    frames = traceback.extract_tb(tb) if tb else []
    path, line = "", 0
    for frame in reversed(frames):
        if frame.filename and _state.get("app_dir") in frame.filename:
            path, line = frame.filename, frame.lineno
            break
    if not path and frames:
        path, line = frames[-1].filename, frames[-1].lineno
    return {
        "type": getattr(exc_type, "__name__", "Exception"),
        "message": str(exc)[:2000],
        "file": path,
        "line": line,
        "traceback": "".join(traceback.format_exception(exc_type, exc, tb))[-6000:],
        "context": context_for(path, line) if path else "",
    }


def pip_name(module: str) -> str:
    root = (module or "").split(".")[0]
    return _PIP_ALIASES.get(root) or _PIP_ALIASES.get(module) or root


def install_module(module: str) -> bool:
    """يثبّت مكتبة ناقصة ويعيد المحاولة مرة واحدة."""
    name = pip_name(module)
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "--no-input", name],
                       capture_output=True, text=True, timeout=180)
        importlib.invalidate_caches()
        importlib.import_module(module)
        record(module, "ModuleNotFoundError", "", "installed", "pip install " + name)
        return True
    except Exception as exc:  # noqa: BLE001
        record(module, "ModuleNotFoundError", "", "install_failed",
               "%s: %s" % (type(exc).__name__, str(exc)[:300]))
        return False


def _ask_llm(path: str, info: dict) -> str:
    llm = _state.get("llm_fn")
    if not llm:
        return ""
    try:
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
    except Exception:  # noqa: BLE001
        return ""
    if len(source) > 120000:
        return ""
    prompt = (
        "إنت مهندس بايثون. الملف ده وقع بخطأ وقت التشغيل. رجّع محتوى الملف كامل بعد"
        " أقل تعديل ممكن (سطر أو سطرين) يصلّح الخطأ. ممنوع تعيد كتابة الملف أو تغيّر"
        " الأسلوب. ممنوع تحذف أي ميزة. رجّع الكود بس بين <file> و </file> من غير أي شرح.\n\n"
        "الملف: %s\nالخطأ: %s: %s\nالسطر: %s\n\nسياق الكود:\n%s\n\nالـtraceback:\n%s\n\n"
        "الكود الحالي:\n%s" % (os.path.basename(path), info["type"], info["message"],
                              info["line"], info["context"], info["traceback"], source)
    )
    try:
        answer = llm(prompt) or ""
    except Exception as exc:  # noqa: BLE001
        record(path, info["type"], "", "llm_failed", "%s: %s" % (type(exc).__name__, str(exc)[:300]))
        return ""
    if "<file>" in answer and "</file>" in answer:
        answer = answer.split("<file>", 1)[1].split("</file>", 1)[0]
    return answer.strip("\n")


def apply_patch(path: str, new_source: str) -> tuple[bool, str]:
    """بوابة الأمان: باك أب، كتابة، py_compile. لو فشل → رجوع فوري."""
    if not new_source.strip():
        return False, "patch فاضي"
    if is_protected(path):
        return False, "ملف محمي — ممنوع التعديل"
    try:
        with open(path, encoding="utf-8") as fh:
            original = fh.read()
    except Exception as exc:  # noqa: BLE001
        return False, "مقدرتش أقرأ الملف: %s" % exc
    if original.strip() == new_source.strip():
        return False, "مفيش تغيير"
    backup = path + ".selfheal.bak"
    try:
        with open(backup, "w", encoding="utf-8") as fh:
            fh.write(original)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new_source)
        py_compile.compile(path, doraise=True)
    except Exception as exc:  # noqa: BLE001
        try:
            with open(backup, encoding="utf-8") as fh:
                restored = fh.read()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(restored)
        except Exception:  # noqa: BLE001
            pass
        return False, "py_compile رفض الباتش: %s" % str(exc)[:300]
    diff = "\n".join(difflib.unified_diff(
        original.splitlines(), new_source.splitlines(),
        fromfile="before/" + os.path.basename(path),
        tofile="after/" + os.path.basename(path), lineterm=""))
    return True, diff[:6000]


def rollback(path: str) -> bool:
    backup = path + ".selfheal.bak"
    if not os.path.exists(backup):
        return False
    try:
        with open(backup, encoding="utf-8") as fh:
            original = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(original)
        py_compile.compile(path, doraise=True)
        return True
    except Exception:  # noqa: BLE001
        return False


def handle(exc_type, exc, tb) -> None:
    """المسار الكامل: وصف → تثبيت مكتبة → باتش → تطبيق → (اختياري) إعادة تشغيل."""
    if issubclass(exc_type, KeyboardInterrupt):
        return
    if exc_type.__name__ in ("ModuleNotFoundError", "ImportError"):
        module = getattr(exc, "name", "") or ""
        if module and install_module(module):
            return
    with _lock:
        if _state.get("busy"):
            return
        _state["busy"] = True
    try:
        if _count_last_hour() >= MAX_PER_HOUR:
            record("", getattr(exc_type, "__name__", "?"), "", "limit_reached",
                   "أكتر من %d إصلاح في الساعة" % MAX_PER_HOUR)
            return
        info = describe(exc_type, exc, tb)
        path = info.get("file") or ""
        if not path or not os.path.exists(path):
            record(path, info["type"], "", "no_file", info["traceback"][-1500:])
            return
        if is_protected(path):
            record(path, info["type"], "", "protected", "ملف محمي")
            return
        new_source = _ask_llm(path, info)
        if not new_source:
            record(path, info["type"], "", "no_patch", info["message"])
            return
        ok, detail = apply_patch(path, new_source)
        record(path, info["type"], detail if ok else "", "applied" if ok else "rejected", detail)
        if ok and _state.get("restart"):
            restart()
    finally:
        _state["busy"] = False


def restart() -> None:
    """إعادة تشغيل العملية — الحالة بتترجع من نفس الأمر."""
    try:
        os.execv(sys.executable, [sys.executable] + sys.argv)
    except Exception:  # noqa: BLE001
        record("", "restart", "", "restart_failed", "محتاج restart يدوي")


def _thread_hook(args) -> None:
    handle(args.exc_type, args.exc_value, args.exc_traceback)


def install(app_dir: str, llm_fn=None, db_path: str = "", restart_on_fix: bool = False,
            exec_fn=None, rows_fn=None) -> None:
    """يركّب الوحدة على البوت: excepthook + threading + asyncio."""
    if _state["installed"]:
        return
    _state.update({"app_dir": os.path.abspath(app_dir), "llm_fn": llm_fn,
                   "db": db_path, "restart": restart_on_fix, "installed": True,
                   "exec_fn": exec_fn, "rows_fn": rows_fn})
    if exec_fn:
        try:
            exec_fn(_SCHEMA[0], ())
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = lambda t, e, tb: handle(t, e, tb)
    threading.excepthook = _thread_hook
    try:
        import asyncio

        def _loop_handler(loop, context):
            exc = context.get("exception")
            if exc is not None:
                handle(type(exc), exc, exc.__traceback__)

        asyncio.get_event_loop().set_exception_handler(_loop_handler)
    except Exception:  # noqa: BLE001
        pass
    record("", "install", "", "ok", "selfheal اشتغل على " + _state["app_dir"])
