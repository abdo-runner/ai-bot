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


def _gemini_image(prompt: str, out_path: str) -> bool:
    """صورة من Gemini image models بنفس مفتاح جوجل الموجود في الـsecrets."""
    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not prompt:
        return False
    if not key:
        return False
    for model in ("gemini-2.5-flash-image", "gemini-3-pro-image-preview"):
        try:
            payload = {"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent?key=%s"
                % (model, key),
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode())
            for part in (data.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                inline = part.get("inlineData") or part.get("inline_data") or {}
                blob = inline.get("data")
                if blob:
                    import base64  # noqa: PLC0415
                    with open(out_path, "wb") as fh:
                        fh.write(base64.b64decode(blob))
                    if os.path.getsize(out_path) > 20000:
                        log("image ok:", model, os.path.getsize(out_path), "bytes")
                        return True
        except Exception as exc:  # noqa: BLE001
            log("image fail:", model, type(exc).__name__, str(exc)[:120])
    return False


def _pollinations_image(prompt: str, out_path: str) -> bool:
    """صورة مجانية بدون مفتاح (pollinations) + تكبير لـ1080x1920."""
    if not prompt:
        return False
    seed = abs(hash(prompt)) % 1000000
    url = ("https://image.pollinations.ai/prompt/%s?nologo=true&seed=%d"
           % (urllib.parse.quote(prompt[:380]), seed))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "zakai-video/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp:
            blob = resp.read()
        if len(blob) < 20000:
            log("pollinations small:", len(blob))
            return False
        with open(out_path, "wb") as fh:
            fh.write(blob)
        try:
            from PIL import Image  # noqa: PLC0415
            im = Image.open(out_path).convert("RGB")
            if im.size != (1080, 1920):
                im = im.resize((1080, 1920), Image.LANCZOS)
                im.save(out_path, "JPEG", quality=92)
        except Exception as exc:  # noqa: BLE001
            log("upscale fail:", type(exc).__name__)
        log("pollinations ok:", os.path.getsize(out_path), "bytes")
        return True
    except Exception as exc:  # noqa: BLE001
        log("pollinations fail:", type(exc).__name__, str(exc)[:120])
        return False


def _make_images(prompts: list) -> list:
    """٦ صور متوازية على الـrunner — مفيش أي حمل على السيرفر."""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    os.makedirs("/tmp/vimgs", exist_ok=True)
    paths = ["/tmp/vimgs/scene%d.jpg" % i for i in range(len(prompts))]

    def work(pair):
        idx, prompt = pair
        full = ("vertical 9:16 cinematic photograph, no text, no watermark: " + prompt)[:400]
        return idx, _gemini_image(full, paths[idx])

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(work, list(enumerate(prompts))))
    ok = [paths[i] for i, good in results if good]
    log("images ready:", len(ok), "of", len(prompts))
    return ok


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
    log("manifest:", manifest.get("seconds"), "s,", len(manifest.get("scenes") or []), "scenes,",
        len(manifest.get("images") or []), "images")
    # الصور بتتولد هنا على الـrunner — السيرفر بيبعت نص بس
    prompts = [str((sc or {}).get("img") or (sc or {}).get("text") or "").strip() for sc in (manifest.get("scenes") or [])]
    if any(prompts) and not manifest.get("images"):
        manifest["images"] = _make_images(prompts)
    clips = manifest.get("clips") or []
    if clips:
        import video_clips  # noqa: PLC0415
        try:
            _crop = float(manifest.get("crop_pct") or 0.10)
        except Exception:  # noqa: BLE001
            _crop = 0.10
        _caps = [str((sc or {}).get("text") or "").strip()
                 for sc in (manifest.get("scenes") or [])]
        out = video_clips.build(clips, crop_pct=_crop, captions=_caps)
        if not out:
            return 1
        try:
            log("upload:", _upload(out, JOB))
        except Exception as exc:  # noqa: BLE001
            log("upload failed:", type(exc).__name__, str(exc)[:160])
            return 1
        return 0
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
