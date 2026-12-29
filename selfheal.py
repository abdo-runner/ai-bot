"""selfheal.py — self-healing for a Python bot process.

Drop this file next to any bot and call `selfheal.install(...)` once at startup.
It does four things, in order of how safe they are:

1. Missing library  -> pip install the package, retry the failed call.
2. Broken code      -> ask an LLM for the smallest possible patch (never a
                       whole-file rewrite), back up the file, apply, and only
                       keep it if `py_compile` passes.
3. Restart + verify -> run the restart hook, then the health check. If the
                       health check fails, restore the backup and restart again.
4. Everything is logged as JSONL and summarised by `report()`.

Hard limits baked in:
  * at most MAX_PER_HOUR repairs (default 3) in a sliding hour,
  * never patch .env / keys / databases / anything outside the project root,
  * every patch keeps a timestamped backup next to the file.

The module never installs anything by itself in tests: `pip_install` and `llm`
are injectable so the whole flow can be exercised offline.
"""
from __future__ import annotations

import importlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Callable, Iterable

MAX_PER_HOUR = 3
MAX_PATCH_LINES = 40
PROTECTED = (
    ".env", ".env.local", ".key", ".pem", ".p12", ".db", ".sqlite", ".sqlite3",
    "id_rsa", "credentials", "secrets",
)
STATE_LOCK = threading.Lock()

# common import name -> pip package name
PIP_ALIASES = {
    "PIL": "pillow", "cv2": "opencv-python", "yaml": "pyyaml", "dotenv": "python-dotenv",
    "telegram": "python-telegram-bot", "bs4": "beautifulsoup4", "dateutil": "python-dateutil",
    "jwt": "pyjwt", "OpenSSL": "pyopenssl", "pkg_resources": "setuptools", "git": "gitpython",
    "nacl": "pynacl", "magic": "python-magic", "serial": "pyserial", "usb": "pyusb",
    "psycopg2": "psycopg2-binary", "MySQLdb": "mysqlclient", "sklearn": "scikit-learn",
}


@dataclass
class Repair:
    at: str
    kind: str                 # "module" | "code" | "rollback"
    target: str
    ok: bool
    detail: str = ""
    file: str | None = None
    backup: str | None = None


@dataclass
class SelfHeal:
    root: str = field(default_factory=lambda: os.getcwd())
    log_path: str = "selfheal.log.jsonl"
    state_path: str = "selfheal.state.json"
    llm: Callable[[str], str] | None = None
    pip_install: Callable[[str], bool] | None = None
    restart: Callable[[], None] | None = None
    healthcheck: Callable[[], bool] | None = None
    max_per_hour: int = MAX_PER_HOUR
    repairs: list[Repair] = field(default_factory=list)

    # ---------------------------------------------------------------- logging
    def _log(self, repair: Repair) -> None:
        self.repairs.append(repair)
        try:
            with open(os.path.join(self.root, self.log_path), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(repair.__dict__, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _state(self) -> dict:
        path = os.path.join(self.root, self.state_path)
        if os.path.exists(path):
            try:
                return json.load(open(path))
            except Exception:
                pass
        return {"attempts": []}

    def _save_state(self, state: dict) -> None:
        try:
            json.dump(state, open(os.path.join(self.root, self.state_path), "w"))
        except Exception:
            pass

    def budget_left(self) -> int:
        state = self._state()
        cutoff = time.time() - 3600
        recent = [a for a in state.get("attempts", []) if a.get("t", 0) > cutoff]
        return max(0, self.max_per_hour - len(recent))

    def _spend(self, kind: str) -> bool:
        with STATE_LOCK:
            state = self._state()
            cutoff = time.time() - 3600
            recent = [a for a in state.get("attempts", []) if a.get("t", 0) > cutoff]
            if len(recent) >= self.max_per_hour:
                return False
            recent.append({"t": time.time(), "kind": kind})
            state["attempts"] = recent
            self._save_state(state)
            return True

    # ------------------------------------------------------------- safe paths
    def _inside(self, path: str) -> bool:
        real = os.path.realpath(path)
        root = os.path.realpath(self.root)
        if not real.startswith(root + os.sep) and real != root:
            return False
        low = os.path.basename(real).lower()
        return not any(low.endswith(p) or p in low for p in PROTECTED)

    # --------------------------------------------------------- 1. missing lib
    @staticmethod
    def missing_module(exc: BaseException) -> str | None:
        if isinstance(exc, ModuleNotFoundError) and exc.name:
            return exc.name.split(".")[0]
        m = re.search(r"No module named '([^']+)'", str(exc))
        return m.group(1).split(".")[0] if m else None

    def default_pip_install(self, package: str) -> bool:
        try:
            subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", package],
                           check=True, capture_output=True, timeout=180)
            return True
        except Exception:
            return False

    def fix_module(self, module: str) -> bool:
        if not self._spend("module"):
            return False
        package = PIP_ALIASES.get(module, module)
        installer = self.pip_install or self.default_pip_install
        ok = bool(installer(package))
        self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="module",
                         target=f"{module} -> {package}", ok=ok,
                         detail="pip install" if ok else "pip install failed"))
        if ok:
            try:
                importlib.invalidate_caches()
                importlib.import_module(module)
            except Exception:
                pass
        return ok

    # ------------------------------------------------------------- 2. patching
    def _patch_prompt(self, file: str, tb: str) -> str:
        try:
            src = open(file, encoding="utf-8").read()
        except Exception:
            src = ""
        return (
            "You are repairing a running Python bot. Return ONLY compact JSON with keys "
            "old and new: the exact snippet to replace (at most 20 lines, copied verbatim "
            f"from the file) and its replacement (at most {MAX_PATCH_LINES} lines). "
            "Do not rewrite the file. Do not touch secrets, .env or databases.\n\n"
            f"TRACEBACK:\n{tb[-2500:]}\n\nFILE {file}:\n{src[-6000:]}"
        )

    @staticmethod
    def parse_patch(raw: str) -> tuple[str, str] | None:
        raw = raw.strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
        try:
            data = json.loads(raw)
        except Exception:
            m = re.search(r"\{.*\}", raw, re.S)
            if not m:
                return None
            try:
                data = json.loads(m.group(0))
            except Exception:
                return None
        old, new = data.get("old"), data.get("new")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            return None
        if new.count("\n") > MAX_PATCH_LINES:
            return None
        return old, new

    def apply_patch(self, file: str, old: str, new: str) -> tuple[bool, str, str | None]:
        """Back up, replace, compile. Restores the backup if compilation fails."""
        if not self._inside(file):
            return False, "refused: protected or outside project", None
        backup = f"{file}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(file, backup)
        try:
            src = open(file, encoding="utf-8").read()
            if old not in src:
                return False, "snippet not found (file changed?)", backup
            open(file, "w", encoding="utf-8").write(src.replace(old, new, 1))
            py_compile.compile(file, doraise=True)
            return True, "patched and compiled", backup
        except Exception as exc:
            shutil.copy2(backup, file)
            return False, f"rolled back: {type(exc).__name__}: {exc}", backup

    def fix_code(self, file: str, tb: str) -> bool:
        if not self.llm:
            self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="code",
                             target=file, ok=False, detail="no llm configured"))
            return False
        if not self._spend("code"):
            return False
        try:
            raw = self.llm(self._patch_prompt(file, tb))
        except Exception as exc:
            self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="code",
                             target=file, ok=False, detail=f"llm failed: {exc}"))
            return False
        patch = self.parse_patch(raw)
        if not patch:
            self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="code",
                             target=file, ok=False, detail="no usable patch"))
            return False
        ok, detail, backup = self.apply_patch(file, *patch)
        self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="code",
                         target=file, ok=ok, detail=detail, file=file, backup=backup))
        if not ok:
            return False
        return self.restart_and_verify(file)

    # ----------------------------------------------------- 3. restart+verify
    def restart_and_verify(self, file: str) -> bool:
        if not self.restart:
            return True                      # nothing to restart: patch stands
        try:
            self.restart()
        except Exception as exc:
            self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="rollback",
                             target=file, ok=False, detail=f"restart failed: {exc}"))
            return self.rollback(file)
        if self.healthcheck:
            try:
                healthy = bool(self.healthcheck())
            except Exception:
                healthy = False
            if not healthy:
                self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="rollback",
                                 target=file, ok=False, detail="healthcheck failed after patch"))
                return self.rollback(file)
        return True

    def rollback(self, file: str) -> bool:
        backups = sorted(p for p in os.listdir(os.path.dirname(file) or ".")
                         if p.startswith(os.path.basename(file) + ".bak-"))
        if not backups:
            return False
        newest = os.path.join(os.path.dirname(file) or ".", backups[-1])
        try:
            shutil.copy2(newest, file)
            py_compile.compile(file, doraise=True)
        except Exception:
            return False
        if self.restart:
            try:
                self.restart()
            except Exception:
                pass
        self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="rollback",
                         target=file, ok=True, detail=f"restored {os.path.basename(newest)}",
                         file=file, backup=newest))
        return True

    # ------------------------------------------------------------- entry point
    def handle(self, exc: BaseException, retry: Callable[[], object] | None = None):
        """Try to repair whatever went wrong; return retry()'s value if it worked."""
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        module = self.missing_module(exc)
        if module:
            if self.fix_module(module) and retry:
                return retry()
            return None
        file = None
        frames = traceback.extract_tb(exc.__traceback__)
        if frames:
            file = frames[-1].filename
        if file and os.path.exists(file):
            if self.fix_code(file, tb) and retry:
                return retry()
        else:
            self._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="code",
                             target=str(file), ok=False, detail="no file to patch"))
        return None

    def report(self, limit: int = 20) -> dict:
        return {
            "budget_left": self.budget_left(),
            "repairs": [r.__dict__ for r in self.repairs[-limit:]],
        }


_DEFAULT: SelfHeal | None = None


def install(**kwargs) -> SelfHeal:
    """Install global hooks. Call once, right after the bot starts."""
    global _DEFAULT
    healer = SelfHeal(**kwargs)
    _DEFAULT = healer

    def sys_hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            healer._log(Repair(at=time.strftime("%Y-%m-%dT%H:%M:%S"), kind="code",
                               target="unhandled", ok=False, detail=text[-300:]))
        finally:
            pass

    def thread_hook(args):
        sys_hook(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = sys_hook
    threading.excepthook = thread_hook
    return healer


def current() -> SelfHeal | None:
    return _DEFAULT


def guarded(fn: Callable, healer: SelfHeal | None = None):
    """Wrap a callable so one failure triggers a repair attempt, then one retry."""
    def wrapper(*args, **kwargs):
        h = healer or _DEFAULT
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            if h is None:
                raise
            result = h.handle(exc, retry=lambda: fn(*args, **kwargs))
            if result is not None:
                return result
            raise
    return wrapper


# --------------------------------------------------------------- llm adapters
def gemini_llm(model: str = "gemini-2.5-flash", api_key: str | None = None,
               timeout: int = 60) -> Callable[[str], str]:
    """Adapter for the bot's existing Google key - no new account, no new bill.

    Reads GOOGLE_API_KEY / GEMINI_API_KEY from the environment when api_key is
    not given. Raises on a missing key so install() can skip code repair while
    keeping the missing-library repair working.
    """
    import urllib.request

    key = api_key or os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("no GOOGLE_API_KEY / GEMINI_API_KEY in the environment")

    def call(prompt: str) -> str:
        url = (f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
               f"?key={key}")
        body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                           "generationConfig": {"temperature": 0, "maxOutputTokens": 1200}}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
        return data["candidates"][0]["content"]["parts"][0]["text"]

    return call
