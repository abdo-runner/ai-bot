#!/usr/bin/env python3
"""فيديو حقيقي من BigModel CogVideoX-Flash: لقطات متولّدة → تركيب → MP4.

المفتاح من متغير البيئة BIGMODEL_API_KEY (مش ملف).
كل لقطة ~٥ ثواني، واللقطات بتتبعت بالتوازي، وبعدها ffmpeg بيقص علامة الركن،
بيعمل crossfade، ويكتب النص العربي على صورة شفافة فوق الفيديو (Pillow — مفيش drawtext).
"""
from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import videomake

BASE = os.environ.get("BM_BASE", "https://open.bigmodel.cn/api/paas/v4")
MODEL = os.environ.get("BM_MODEL", "cogvideox-flash")
SIZE = os.environ.get("BM_SIZE", "1280x720")
W, H, FPS = 1280, 720, 30
CROP = "1140:641:0:0"          # علامة "AI生成" في الركن → تتقص
SHOT_SECONDS = 5.0             # طول اللقطة من المزوّد
logger = logging.getLogger("videobig")


def key() -> str:
    return (os.environ.get("BIGMODEL_API_KEY") or os.environ.get("ZHIPU_API_KEY") or "").strip()


def available() -> bool:
    return bool(key())


def _req(method: str, path: str, body: dict | None = None, timeout: int = 90) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Authorization": "Bearer " + key(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode() or "{}")
        except Exception:  # noqa: BLE001
            return exc.code, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": f"{type(exc).__name__}: {exc}"}


def _submit(prompt: str, size: str = "", image_url: str = "") -> str:
    body = {"model": MODEL, "prompt": prompt,
            "quality": os.environ.get("BM_QUALITY", "quality"),
            "with_audio": False, "size": (size or SIZE), "fps": FPS}
    if image_url:
        body["image_url"] = image_url
    for attempt in range(4):
        status, res = _req("POST", "/videos/generations", body)
        if status == 200:
            break
        blob = json.dumps(res, ensure_ascii=False)
        if status == 429 or "1302" in blob:      # حد المعدل: نستنى ونعيد
            wait = 12 * (attempt + 1)
            logger.info("big rate limited, sleep %ss", wait)
            time.sleep(wait)
            continue
        raise RuntimeError("submit %s: %s" % (status, blob[:200]))
    else:
        raise RuntimeError("submit rate-limited after retries")
    task_id = res.get("id") or res.get("request_id")
    if not task_id:
        raise RuntimeError("no task id: %s" % json.dumps(res, ensure_ascii=False)[:200])
    return str(task_id)


def _wait(task_id: str, deadline: float) -> str:
    while time.time() < deadline:
        status, res = _req("GET", "/async-result/" + task_id)
        state = (res.get("task_status") or "").upper()
        if state == "SUCCESS":
            vr = res.get("video_result")
            url = vr[0].get("url") if isinstance(vr, list) and vr else res.get("url")
            if not url:
                raise RuntimeError("no url: %s" % json.dumps(res, ensure_ascii=False)[:200])
            return url
        if state in ("FAIL", "FAILED"):
            raise RuntimeError("task failed: %s" % json.dumps(res, ensure_ascii=False)[:200])
        time.sleep(4)
    raise RuntimeError("timeout waiting for %s" % task_id)


def _download(url: str, out: str) -> str:
    with urllib.request.urlopen(url, timeout=300) as resp, open(out, "wb") as fh:
        fh.write(resp.read())
    if os.path.getsize(out) < 10000:
        raise RuntimeError("tiny clip: %d bytes" % os.path.getsize(out))
    return out


def shot(prompt: str, out: str, deadline_seconds: float = 420, image_url: str = "") -> str:
    """لقطة واحدة: إرسال → انتظار → تنزيل. بيرفع استثناء لو فشلت."""
    started = time.time()
    try:
        task_id = _submit(prompt, "", image_url)
        logger.info("big submit ok task=%s image=%s", task_id, bool(image_url))
        url = _wait(task_id, time.time() + deadline_seconds)
    except Exception as exc:  # noqa: BLE001
        if "1301" in str(exc) or "contentFilter" in str(exc):
            neutral = ("cinematic wide establishing shot, golden hour light, calm atmosphere, "
                       "slow smooth camera move, high detail, no text")
            logger.info("big content filter hit, retrying neutral prompt")
            task_id = _submit(neutral)
            url = _wait(task_id, time.time() + deadline_seconds)
        else:
            raise
    logger.info("big task ready in %.1fs", time.time() - started)
    path = _download(url, out)
    logger.info("big clip %s bytes=%d", os.path.basename(out), os.path.getsize(path))
    return path


# ------------------------------------------------------------------ captions
def _caption_png(text: str, out: str) -> bool:
    """صورة شفافة ١٢٨٠×٧٢٠ فيها النص العربي في نص تحت، مع خلفية داكنة خفيفة."""
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    font_file = videomake.font_path()
    if not font_file:
        return False
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text = videomake._shaped(text or "")
    if not text.strip():
        return False
    size = 46
    while size > 26:
        try:
            font = ImageFont.truetype(font_file, size)
        except Exception:  # noqa: BLE001
            return False
        lines = videomake._wrap(draw, text, font, int(W * 0.86))
        widths = [draw.textlength(line, font=font) for line in lines]
        if widths and max(widths) <= W * 0.88:
            break
        size -= 4
    line_h = size + 10
    total_h = line_h * len(lines)
    y = H - total_h - 56
    for line in lines:
        width = draw.textlength(line, font=font)
        x = (W - width) / 2
        box = [x - 18, y - 8, x + width + 18, y + line_h + 2]
        draw.rectangle(box, fill=(0, 0, 0, 140))
        draw.text((x, y), line, font=font, fill=(255, 255, 255, 245))
        y += line_h
    img.save(out)
    return True


def _title_png(text: str, out: str) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    font_file = videomake.font_path()
    if not font_file:
        return False
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text = videomake._shaped(text or "")
    if not text.strip():
        return False
    font = ImageFont.truetype(font_file, 34)
    width = draw.textlength(text, font=font)
    x, y = 46, 40
    draw.rectangle([x - 16, y - 8, x + width + 16, y + 46], fill=(0, 0, 0, 130))
    draw.text((x, y), text, font=font, fill=(255, 255, 255, 240))
    img.save(out)
    return True


# ------------------------------------------------------------------ compose
def compose(shots: list[str], captions: list[str], out: str, duration: float,
            title: str = "", work: str = "", say=None) -> bool:
    say = say or (lambda *a, **k: None)
    n = len(shots)
    if n == 0:
        return False
    fade = 0.25
    seg = (duration + fade * (n - 1)) / n
    ffbin = "/usr/bin/ffmpeg" if os.path.exists("/usr/bin/ffmpeg") else videomake.ffmpeg()
    cmd = [ffbin, "-y", "-loglevel", "error"]
    for path in shots:
        cmd += ["-i", path]
    overlays = []           # (png_path, start, end)
    if work:
        if title:
            tpath = os.path.join(work, "cap_title.png")
            if _title_png(title, tpath):
                overlays.append((tpath, 0.2, max(0.6, duration - 0.4)))
        for i, cap in enumerate(captions[:n]):
            cpath = os.path.join(work, "cap_%d.png" % i)
            if not _caption_png(cap, cpath):
                continue
            start = max(0.0, i * (seg - fade) + 0.15)
            end = duration - 0.3 if i == n - 1 else min(duration, (i + 1) * (seg - fade) + fade - 0.1)
            overlays.append((cpath, start, end))
    for png, _s, _e in overlays:
        cmd += ["-loop", "1", "-i", png]
    graph = []
    for i in range(n):
        graph.append(
            "[%d:v]trim=0:%.3f,setpts=PTS-STARTPTS,crop=%s,scale=%d:%d:flags=lanczos,"
            "setsar=1,fps=%d,format=yuv420p[v%d]" % (i, seg, CROP, W, H, FPS, i))
    cur = "v0"
    for i in range(1, n):
        nxt = "x%d" % i
        offset = i * (seg - fade)
        graph.append("[%s][v%d]xfade=transition=fade:duration=%.3f:offset=%.3f[%s]"
                     % (cur, i, fade, offset, nxt))
        cur = nxt
    for j, (_png, start, end) in enumerate(overlays):
        nxt = "o%d" % j
        graph.append("[%s][%d:v]overlay=0:0:enable='between(t,%.2f,%.2f)'[%s]"
                     % (cur, n + j, start, end, nxt))
        cur = nxt
    graph.append("[%s]fade=t=in:st=0:d=0.3,fade=t=out:st=%.2f:d=0.4[vout]"
                 % (cur, max(0.0, duration - 0.5)))
    graph_text = ";\n".join(graph)
    cmd += ["-filter_complex", graph_text, "-map", "[vout]",
            "-t", "%.3f" % duration, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", out]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except Exception as exc:  # noqa: BLE001
        say("compose exception: %s" % type(exc).__name__)
        return False
    if proc.returncode != 0 or not os.path.exists(out):
        say("compose failed: %s" % (proc.stderr or "")[-600:])
        return False
    return os.path.getsize(out) > 20000


def probe(path: str) -> dict:
    try:
        proc = subprocess.run(
            [videomake.ffmpeg().replace("ffmpeg", "ffprobe") if "ffprobe" in videomake.ffmpeg() else "ffprobe",
             "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,width,height,duration:format=duration,size",
             "-of", "json", path],
            capture_output=True, text=True, timeout=60)
        return json.loads(proc.stdout or "{}")
    except Exception:  # noqa: BLE001
        return {}


# ------------------------------------------------------------------ build
def build(topic: str, work: str, seconds: int = 10, style: str = "", say=None) -> dict:
    """فيديو حقيقي: سكريبت → لقطات متولّدة بالتوازي → تركيب. بيرجّع نفس شكل build_video."""
    say = say or (lambda *a, **k: None)
    if not available():
        return {"ok": False, "error": "no-key"}
    os.makedirs(work, exist_ok=True)
    seconds = max(5, min(60, int(seconds or 10)))
    started = time.time()
    shots_needed = max(1, min(4, int(round(seconds / SHOT_SECONDS))))
    prompts, captions, title = _plan(topic, shots_needed, style, say)
    say("big: %d shots, %ds, prompts=%s" % (len(prompts), seconds, prompts))

    def _one(i: int) -> str:
        out = os.path.join(work, "big%d.mp4" % i)
        try:
            return shot(prompts[i], out)
        except Exception as exc:  # noqa: BLE001
            say("big shot %d failed: %s" % (i, str(exc)[:160]))
            return ""

    # المزوّد بيرفض الطلبات المتزامنة (429/1302) — لقطة ورا لقطة بفاصل بسيط
    results = []
    for i in range(len(prompts)):
        results.append(_one(i))
        if i + 1 < len(prompts):
            time.sleep(6)
    clips = [r for r in results if r]
    if not clips:
        return {"ok": False, "error": "all-shots-failed"}
    caps = captions[:len(clips)]
    final = os.path.join(work, "final_big.mp4")
    if not compose(clips, caps, final, seconds, title=title, work=work, say=say):
        return {"ok": False, "error": "compose"}
    timings = {"shots": round(time.time() - started, 1), "total": round(time.time() - started, 1)}
    say("big done: %s bytes=%d timings=%s" % (final, os.path.getsize(final), timings))
    return {"ok": True, "file": final, "scenes": len(clips), "caption": title or topic,
            "timings": timings, "tags": [], "lines": caps, "seconds": seconds,
            "target_seconds": seconds, "missing_images": 0, "designed_frames": 0,
            "sync": "bigmodel cogvideox-flash + ffmpeg", "engine": "bigmodel",
            "bytes": os.path.getsize(final)}


def _plan(topic: str, count: int, style: str, say,
          translate: bool = True, scene_en: str = "") -> tuple[list[str], list[str], str]:
    """خطة اللقطات: نحاول نجيبها من مولّد السكريبت، ولو فشل نبنيها من الموضوع."""
    prompts: list[str] = []
    captions: list[str] = []
    title = (topic or "").strip()[:70]
    # فلتر المزوّد بيرفض النص العربي الخام — بنحوّل الموضوع لوصف إنجليزي بصري الأول
    look = (style.strip() or
            "cinematic wide shot, golden hour light, slow smooth camera, high detail, no text")
    shots_en = ("establishing wide view", "close detail shot",
                "slow pan across the scene", "final wide shot")
    english = (scene_en or "").strip() or (_english_scene(topic) if translate else "")
    if english:
        logger.info("big english scene: %s", english[:120])
    # كل لقطة لازم تكون مختلفة ١٠٠٪: زاوية + تفصيلة مختلفة، ومفيش وصف متكرر
    details = ("", "wider frame with open sky", "different corner of the same place",
               "closer detail of the textures", "from a higher viewpoint",
               "from street level looking up", "opposite side, warmer light",
               "through an archway", "distant overview", "near the water edge")
    seen: set[str] = set()
    while len(prompts) < count:
        idx = len(prompts)
        base = english or topic
        detail = details[idx % len(details)]
        prompt = ("%s — %s%s, %s" % (base, shots_en[idx % len(shots_en)],
                                     (", " + detail) if detail else "", look)).strip()[:400]
        key = prompt[:60].lower()
        if key in seen:
            prompt = ("%s — %s, %s" % (base, _VARIANTS[idx % len(_VARIANTS)], look))[:400]
            key = prompt[:60].lower()
        seen.add(key)
        prompts.append(prompt)
    while len(captions) < count:
        captions.append(topic)
    return prompts, captions, title

def plan_urls(topic: str, seconds: int = 10, style: str = "", say=None,
              translate: bool = True, scene_en: str = "", prompts=None,
              size: str = "") -> dict:
    """بيسجّل لقطات مختلفة على المزوّد بالتوازي، بيرجّع روابط + الوقت المتوقع.

    - لقطة لكل ٥ ثواني (٣٠ ث = ٦ لقطات).
    - التوازي ٢ في المرة (المزوّد بيرفض أكتر من كده بـ429).
    - كل لقطة ليها وصف مختلف فعليًا، ولو لقطة فشلت بتتعاد مرة واحدة بالباقي.
    """
    say = say or (lambda *a, **k: None)
    if not available():
        return {"ok": False, "error": "no-key"}
    seconds = max(5, min(60, int(seconds or 10)))
    count = max(1, min(8, int(round(seconds / SHOT_SECONDS))))
    prompts, captions, title = _plan(topic, count, style, say, translate=translate,
                                     scene_en=scene_en)
    given = [str(x).strip() for x in (prompts or []) if str(x).strip()]
    if given:
        count = max(1, min(8, len(given)))
        prompts = [g[:400] for g in given[:count]]
        captions = (captions + [topic] * count)[:count]
        logger.info("big prompts from the bot scenes: %d", len(prompts))
    started = time.time()
    logger.info("big plan: %d shots for %ds", len(prompts), seconds)

    lock = threading.Semaphore(2)      # سقف التزامن مع المزوّد
    tasks: list[str] = []
    submit_lock = threading.Lock()

    def _submit_one(prompt: str) -> None:
        with lock:
            for attempt in range(2):
                try:
                    task_id = _submit(prompt if attempt == 0 else _vary(prompt), size)
                    with submit_lock:
                        tasks.append(task_id)
                    logger.info("big submit ok task=%s (%d)", task_id, len(tasks))
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.info("big submit failed (%d): %s", attempt + 1, str(exc)[:120])
            return

    threads = [threading.Thread(target=_submit_one, args=(p,), daemon=True) for p in prompts]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)
    if not tasks:
        return {"ok": False, "error": "no-tasks"}

    deadline = time.time() + 420
    urls: list[str] = []
    for task_id in tasks:
        try:
            urls.append(_wait(task_id, deadline))
            logger.info("big task ready url ok (%d/%d)", len(urls), len(tasks))
        except Exception as exc:  # noqa: BLE001
            logger.info("big task failed: %s", str(exc)[:120])
    if not urls:
        return {"ok": False, "error": "no-clips"}
    elapsed = round(time.time() - started, 1)
    # تقدير الوقت الكلي: اللي اتقاس + التركيب على الـrunner (~٤٥ ث)
    eta = int(elapsed + 50)
    logger.info("big plan done: %d/%d clips in %.1fs (eta %ds)", len(urls), len(tasks), elapsed, eta)
    return {"ok": True, "clips": urls, "captions": captions[:len(urls)],
            "title": title, "seconds": seconds, "shots": len(urls),
            "elapsed": elapsed, "eta": eta}


_VARIANTS = ("wide establishing shot", "low angle tracking shot", "close detail shot",
             "aerial drone view", "slow dolly forward", "side pan", "overhead view",
             "golden hour backlight", "blue hour wide shot", "night lights wide shot")


def plan_i2v(images, motions, size: str = "1080x1920") -> dict:
    """صورة→فيديو: كل صورة بتتحرك بكليب ٥ ثواني. ٣ طلبات متزامنة كحد أقصى."""
    started = time.time()
    results: list = [None] * len(images)
    lock = threading.Semaphore(3)

    def one(i: int) -> None:
        with lock:
            for attempt in range(2):
                try:
                    tid = _submit(motions[i], size, images[i])
                    logger.info("i2v submit ok %d/%d", i + 1, len(images))
                    results[i] = _wait(tid, time.time() + 420)
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.info("i2v clip %d failed (%d): %s", i + 1, attempt + 1, str(exc)[:110])

    threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(len(images))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=480)
    clips = [u for u in results if u]
    logger.info("i2v done: %d/%d in %.1fs", len(clips), len(images), time.time() - started)
    return {"ok": bool(clips), "clips": clips, "elapsed": round(time.time() - started, 1)}


def _vary(prompt: str) -> str:
    """وصف بديل مختلف فعليًا — لما لقطة تفشل أو يتكرر وصف."""
    pick = _VARIANTS[int(time.time() * 1000) % len(_VARIANTS)]
    base = prompt.split(" — ")[0][:180]
    return ("%s — %s, cinematic, high detail, no text" % (base, pick))[:400]


def _english_scene(topic: str) -> str:
    """وصف إنجليزي قصير للمشهد — نداء HTTP مباشر لـGroq من نفس الـthread (بدون loop)."""
    key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if key:
        try:
            body = json.dumps({
                "model": (os.environ.get("GROQ_MODEL") or "openai/gpt-oss-120b"),
                "messages": [
                    {"role": "system",
                     "content": ("Turn the user's idea into ONE short English description of a video "
                                 "scene (max 16 words). Describe only place, scenery, lighting and "
                                 "camera movement. No people, no names, no brands, no text on screen. "
                                 "Reply with the description only.")},
                    {"role": "user", "content": topic}],
                "max_tokens": 60, "temperature": 0.3}).encode()
            req = urllib.request.Request(
                "https://api.groq.com/openai/v1/chat/completions", data=body,
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode())
            text = (data["choices"][0]["message"]["content"] or "").strip().split("\n")[0].strip()
            text = "".join(ch for ch in text if ord(ch) < 0x600)  # إنجليزي بس
            if text:
                logger.info("big english scene (groq): %s", text[:120])
                return text[:180]
        except Exception as exc:  # noqa: BLE001
            logger.info("big english scene groq failed: %s", type(exc).__name__)
    # بديل ثابت لو الترجمة فشلت — وصف إنجليزي محايد بدل العربي اللي الفلتر بيرفضه
    logger.info("big english scene: static fallback")
    return "cinematic wide establishing shot, golden hour light, calm atmosphere, slow camera pan"
