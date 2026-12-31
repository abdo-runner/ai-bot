"""apk_build — يبني APK من صفحة تطبيق عبر GitHub Actions (بدون Android SDK على السيرفر).

الاستخدام من البوت:
    from apk_build import build_apk
    path = await asyncio.to_thread(build_apk, slug, html_text, title)
    # path = /tmp/zk_apk/<slug>.apk  → ابعته بـ send_document

محتاج: GITHUB_TOKEN (Actions + Contents على abdo-runner/ai-bot)
اختياري: GITHUB_REPO (افتراضي abdo-runner/ai-bot), APK_WORKFLOW (افتراضي apk.yml),
        APK_REF (افتراضي main), APK_DIR (افتراضي apk)
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

API = "https://api.github.com"
REPO = os.environ.get("GITHUB_REPO", "abdo-runner/ai-bot")
WORKFLOW = os.environ.get("APK_WORKFLOW", "apk.yml")
REF = os.environ.get("APK_REF", "main")
SUBDIR = os.environ.get("APK_DIR", "apk")
OUT_DIR = Path(os.environ.get("APK_OUT", "/tmp/zk_apk"))


def _token() -> str:
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    if not tok:
        raise RuntimeError("GITHUB_TOKEN missing")
    return tok


def _req(path: str, method: str = "GET", body: dict | None = None, raw: bool = False):
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + _token())
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "zakai-apk")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = resp.read()
    return payload if raw else (json.loads(payload) if payload else {})


def build_apk(slug: str, html_text: str, title: str = "", app_id: str = "",
              timeout_s: int = 1500, poll_s: int = 12) -> str:
    """يشغّل الـworkflow، يستنى، ينزّل الـartifact، ويرجّع مسار ملف APK."""
    app_id = app_id or ("com.zakai." + "".join(c for c in slug.lower() if c.isalnum())[:20])
    before = _req("/repos/%s/actions/workflows/%s/runs?per_page=1" % (REPO, WORKFLOW))
    prev_id = (before.get("workflow_runs") or [{}])[0].get("id")
    _req("/repos/%s/actions/workflows/%s/dispatches" % (REPO, WORKFLOW), "POST", {
        "ref": REF,
        "inputs": {"app_name": (title or slug)[:60], "slug": slug[:40],
                   "html_b64": base64.b64encode(html_text.encode("utf-8")).decode(),
                   "app_id": app_id},
    })
    run = None
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        runs = _req("/repos/%s/actions/workflows/%s/runs?event=workflow_dispatch&per_page=5"
                    % (REPO, WORKFLOW)).get("workflow_runs") or []
        for r in runs:
            if r.get("id") != prev_id:
                run = r
                break
        if run and run.get("status") == "completed":
            break
        time.sleep(poll_s)
    if not run:
        raise RuntimeError("workflow did not start")
    if run.get("conclusion") != "success":
        raise RuntimeError("workflow %s: %s" % (run.get("conclusion"), run.get("html_url")))
    arts = _req("/repos/%s/actions/runs/%s/artifacts" % (REPO, run["id"])).get("artifacts") or []
    if not arts:
        raise RuntimeError("no artifact")
    blob = _req(arts[0]["archive_download_url"], raw=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUT_DIR / ("%s.apk" % slug)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        apk = [n for n in z.namelist() if n.lower().endswith(".apk")]
        if not apk:
            raise RuntimeError("artifact has no apk")
        target.write_bytes(z.read(apk[0]))
    return str(target)
