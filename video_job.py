"""رندر فيديو زكاي على الـrunner: السيرفر بيجهّز المشاهد والصور، والـrunner بيركّب بس.

الاستخدام (من الوركفلو):
    APP_URL=... APP_KEY=... VIDEO_JOB=<id> python video_job.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

APP = os.environ.get("APP_URL", "").rstrip("/")
KEY = os.environ.get("APP_KEY", "").strip()
JOB = os.environ.get("VIDEO_JOB", "").strip()
STARTED = time.time()


def log(*parts) -> None:
    print("[%5.1fs]" % (time.time() - STARTED), *parts, flush=True)


def _post_result(payload: dict) -> str:
    url = "%s/api/video/result?key=%s" % (APP, urllib.parse.quote(KEY))
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read().decode()[:300]


def _upload(path: str, job: str) -> str:
    """بيرفع الملف نفسه للبوت (multipart بسيط بدون مكتبات زيادة)."""
    boundary = "----zakai%d" % int(time.time())
    with open(path, "rb") as fh:
        blob = fh.read()
    parts = []
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"job\"\r\n\r\n%s\r\n"
                  % (boundary, job)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"video.mp4\"\r\n"
                  "Content-Type: video/mp4\r\n\r\n" % boundary).encode())
    parts.append(blob)
    parts.append(("\r\n--%s--\r\n" % boundary).encode())
    body = b"".join(parts)
    url = "%s/api/video/upload?key=%s" % (APP, urllib.parse.quote(KEY))
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "multipart/form-data; boundary=%s" % boundary})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read().decode()[:300]


def main() -> int:
    if not APP or not KEY or not JOB:
        log("APP_URL/APP_KEY/VIDEO_JOB مش مضبوطين")
        return 1
    try:
        man_url = "%s/api/video/manifest?key=%s&id=%s" % (
            APP, urllib.parse.quote(KEY), urllib.parse.quote(JOB))
        with urllib.request.urlopen(man_url, timeout=90) as resp:
            manifest = json.loads(resp.read().decode())
    except Exception as exc:  # noqa: BLE001
        log("manifest failed:", type(exc).__name__, str(exc)[:160])
        return 1
    log("manifest:", manifest.get("seconds"), "s,", len(manifest.get("images") or []), "images")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import video_render  # noqa: PLC0415

    spec = dict(manifest)
    spec["out"] = "/tmp/zakai_video.mp4"
    result = video_render.render(spec)
    log("render:", json.dumps(result, ensure_ascii=False)[:300])
    if not result.get("ok"):
        try:
            _post_result({"job": JOB, "ok": False, "error": str(result.get("error"))[:200]})
        except Exception as exc:  # noqa: BLE001
            log("post fail:", type(exc).__name__)
        return 1
    try:
        log("upload:", _upload(result["path"], JOB))
    except Exception as exc:  # noqa: BLE001
        log("upload failed:", type(exc).__name__, str(exc)[:160])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
