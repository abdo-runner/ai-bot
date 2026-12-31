"""رندر فيديو زكاي على GitHub Actions.

بيسحب جوب معلّق من البوت (endpoint محمي بمفتاح)، بيرندر الفيديو على الـrunner،
وبيرجّع الملف للبوت اللي بيبعته لعبدو في رسالة واحدة بالكابشن.
"""
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid

import cine

APP_URL = os.environ.get("APP_URL", "").rstrip("/")

def _download(url, path):
    import urllib.request
    with urllib.request.urlopen(url, timeout=180) as resp, open(path, "wb") as fh:
        fh.write(resp.read())
    return path

APP_KEY = os.environ.get("APP_KEY", "").strip()
WORK = os.environ.get("RENDER_WORK", "/tmp/zakai-job")
STARTED = time.time()


def log(*args):
    print("[%6.1fs]" % (time.time() - STARTED), *args, flush=True)


def _call(path, params=None, data=None, headers=None, timeout=180):
    url = APP_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def manual_job():
    """جوب بيتشغّل بإيد من الـworkflow (workflow_dispatch) — للعينات والتجارب."""
    topic = os.environ.get("MANUAL_TOPIC", "").strip()
    script = os.environ.get("MANUAL_SCRIPT", "").strip()
    if not topic and not script:
        return None
    try:
        target = float(os.environ.get("MANUAL_TARGET") or 0)
    except ValueError:
        target = 0
    return {
        "id": os.environ.get("MANUAL_JOB_ID", "").strip() or ("m" + uuid.uuid4().hex[:10]),
        "topic": topic or "فكرة",
        "script": script or topic,
        "voice": os.environ.get("MANUAL_VOICE", "").strip() or "ar-EG-ShakirNeural",
        "rate": os.environ.get("MANUAL_RATE", "").strip() or "-12%",
        "caption": os.environ.get("MANUAL_CAPTION", "").strip(),
        "chat_id": None,
        "target": target or None,
        "fast": os.environ.get("MANUAL_FAST", "") == "1",
        "force_kb": os.environ.get("MANUAL_KB", "") == "1",
    }


def get_pending():
    raw = _call("/api/render/pending", {"key": APP_KEY}, timeout=60)
    data = json.loads(raw.decode("utf-8"))
    return data.get("job")


def _edge_say(text, voice, rate, path):
    import edge_tts

    async def _run(v, r):
        communicate = edge_tts.Communicate(text, v, rate=r)
        await communicate.save(path)

    for attempt in range(3):
        name = voice if attempt % 2 == 0 else "ar-EG-SalmaNeural"
        try:
            asyncio.run(_run(name, rate))
            if os.path.exists(path) and os.path.getsize(path) > 1500:
                log("edge-tts ok:", name)
                return True
        except Exception as exc:  # noqa: BLE001
            log("edge-tts failed:", name, type(exc).__name__, str(exc)[:120])
            time.sleep(2 + attempt * 2)
    return False


def _edge_single(text, voice, rate, path):
    """صوت واحد للفيلم كله بنداء edge واحد — مفيش تبديل أصوات بين السطور."""
    import edge_tts

    async def _run(v, r):
        communicate = edge_tts.Communicate(text, v, rate=r)
        await communicate.save(path)

    for attempt in range(4):
        try:
            asyncio.run(_run(voice, rate))
            if os.path.exists(path) and os.path.getsize(path) > 1500:
                log("edge-tts single ok:", voice)
                return True
        except Exception as exc:  # noqa: BLE001
            log("edge-tts single failed:", voice, type(exc).__name__, str(exc)[:120])
            time.sleep(2 + attempt * 2)
    return False


def _gemini_say(text, path):
    import base64

    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not key:
        return False
    for voice in ("Orus", "Kore"):
        try:
            payload = {"contents": [{"parts": [{"text": text}]}],
                       "generationConfig": {"responseModalities": ["AUDIO"],
                                            "speechConfig": {"voiceConfig": {
                                                "prebuiltVoiceConfig": {"voiceName": voice}}}}}
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/"
                "gemini-2.5-flash-preview-tts:generateContent?key=" + key,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode())
            pcm = b""
            for part in data["candidates"][0]["content"]["parts"]:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    pcm = base64.b64decode(inline["data"])
                    break
            if len(pcm) < 2000:
                continue
            raw = path + ".pcm"
            with open(raw, "wb") as fh:
                fh.write(pcm)
            run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "s16le", "-ar", "24000",
                             "-ac", "1", "-i", raw, "-c:a", "libmp3lame", "-b:a", "128k", path])
            os.remove(raw)
            if run.returncode == 0 and os.path.getsize(path) > 2000:
                log("gemini tts ok:", voice)
                return True
        except Exception as exc:  # noqa: BLE001
            log("gemini tts failed:", voice, type(exc).__name__, str(exc)[:120])
    return False


def say(text, path, voice, rate):
    """بيرجّع اسم المحرك اللي نجح (edge / gemini / gtts) أو None."""
    if _edge_say(text, voice, rate, path):
        return "edge"
    if _gemini_say(text, path):
        return "gemini"
    try:
        from gtts import gTTS
        gTTS(text=text, lang="ar").save(path)
        if os.path.exists(path) and os.path.getsize(path) > 1500:
            log("gtts fallback")
            return "gtts"
    except Exception as exc:  # noqa: BLE001
        log("gtts failed:", type(exc).__name__, str(exc)[:120])
    return None


def post_result(job_id, status, report=None, error="", mp4=None, caption=""):
    boundary = "----zakai" + uuid.uuid4().hex
    body = bytearray()
    fields = {"id": job_id, "status": status, "error": error[:500],
              "report": json.dumps(report or {}, ensure_ascii=False), "caption": caption[:1000]}
    for name, value in fields.items():
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                 % (boundary, name, value)).encode("utf-8")
    if mp4 and os.path.exists(mp4):
        body += ("--%s\r\nContent-Disposition: form-data; name=\"video\"; filename=\"zakai.mp4\"\r\n"
                 "Content-Type: video/mp4\r\n\r\n" % boundary).encode()
        with open(mp4, "rb") as fh:
            body += fh.read()
        body += b"\r\n"
    body += ("--%s--\r\n" % boundary).encode()
    raw = _call("/api/render/result", {"key": APP_KEY}, bytes(body),
                {"Content-Type": "multipart/form-data; boundary=%s" % boundary}, timeout=300)
    log("result posted:", raw.decode("utf-8", "replace")[:200])


def _gemini_text(prompt, timeout=60):
    """نداء نص واحد لموديلات Gemini — للسكربت والكابشن على الـrunner (ذاكرة 7 جيجا)."""
    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not key:
        return ""
    for model in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"):
        try:
            url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                   "%s:generateContent?key=%s" % (model, key))
            req = urllib.request.Request(
                url,
                data=json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode())
            parts = data["candidates"][0]["content"]["parts"]
            text = " ".join(p.get("text", "") for p in parts if p.get("text")).strip()
            if text:
                log("text model ok:", model)
                return text
        except Exception as exc:  # noqa: BLE001
            log("text model failed:", model, type(exc).__name__, str(exc)[:120])
    return ""


def make_script(topic, target=None):
    seconds = int(target or 20)
    words = max(25, int(seconds * 2.2))
    prompt = ("اكتب سكربت فيديو قصير جدًا (%d ثانية كلام، حوالي %d كلمة) بالمصري الطبيعي "
              "عن الموضوع ده، من غير مقدمات ولا عناوين ولا إيموجي. "
              "كل جملة قصيرة ٧-٩ كلمات وكل جملة في سطر لوحدها. الكلام بس.\n"
              "الموضوع: %s" % (seconds, words, topic))
    return _gemini_text(prompt)


def make_caption(topic):
    txt = _gemini_text("اكتب كابشن قصير جدًا (سطر واحد) بالمصري عن: " + topic)
    return (txt or topic).strip()[:300]


def _first_image(job, work):
    """صورة للـKen Burns: صورة من الجوب، أو أي صورة في مجلد العمل، أو بوستر مولّد."""
    src = (job.get("image_url") or job.get("image") or "").strip()
    if src.startswith("http"):
        try:
            path = os.path.join(work, "kb_in.jpg")
            _download(src, path)
            if os.path.getsize(path) > 2000:
                log("kenburns image: من الجوب")
                return path
        except Exception as exc:  # noqa: BLE001
            log("kb image download failed:", type(exc).__name__, str(exc)[:120])
    try:
        for name in sorted(os.listdir(work)):
            if name.lower().endswith((".jpg", ".jpeg", ".png")):
                path = os.path.join(work, name)
                if os.path.getsize(path) > 2000:
                    log("kenburns image:", name)
                    return path
    except OSError:
        pass
    poster = os.path.join(work, "kb_poster.jpg")
    for src_filter in ("gradients=s=1280x720:c0=0x0f1220:c1=0x2b3a67:d=1",
                       "color=c=0x101820:s=1280x720:d=1"):
        run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                         "-i", src_filter, "-frames:v", "1", poster])
        if run.returncode == 0 and os.path.exists(poster) and os.path.getsize(poster) > 1000:
            log("kenburns image: بوستر مولّد")
            return poster
    return None


def _kenburns_mp4(job, work, audio=None):
    """MP4 من صورة (Ken Burns) — من غير شبكة ولا مفاتيح. بيرجّع المسار أو None."""
    img = _first_image(job, work)
    if not img:
        return None
    try:
        seconds = float(job.get("target") or 5)
    except (TypeError, ValueError):
        seconds = 5.0
    seconds = max(3.0, min(seconds, 30.0))
    out = os.path.join(work, "kenburns.mp4")
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kenburns.py")
    args = [sys.executable, script, "--image", img, "--out", out,
            "--seconds", "%.2f" % seconds]
    if audio and os.path.exists(audio):
        args += ["--audio", audio]
    started = time.time()
    try:
        run = subprocess.run(args, capture_output=True, text=True, timeout=180)
    except Exception as exc:  # noqa: BLE001
        log("kenburns crashed:", type(exc).__name__, str(exc)[:150])
        return None
    log("kenburns:", round(time.time() - started, 2), "s rc", run.returncode,
        (run.stdout or "")[-160:].replace("\n", " "))
    if run.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 20000:
        return out
    log("kenburns stderr:", (run.stderr or "")[-200:])
    return None


def _fail_or_kenburns(job, job_id, work, caption, error, audio=None):
    """لو الرندر الذكي فشل: نطلّع MP4 مضمون بدل رسالة فشل."""
    mp4 = _kenburns_mp4(job, work, audio)
    if mp4:
        post_result(job_id, "done",
                    report={"ok": True, "engine": "kenburns",
                            "seconds": round(time.time() - STARTED, 1),
                            "mb": round(os.path.getsize(mp4) / 1048576, 2),
                            "note": error[:200]},
                    mp4=mp4, caption=caption)
        return 0
    post_result(job_id, "failed", error=error)
    return 1


def _fallback_lines(topic, want):
    """سكربت احتياطي من الموضوع نفسه — عشان الفيديو ما يتحولش لصورة واحدة فاضية."""
    topic = (topic or "فكرة").strip()
    base = [
        topic,
        "خلينا نتكلم عن %s بشكل بسيط" % topic,
        "أهم حاجة في %s إنك تشوفها بنفسك" % topic,
        "وفي الآخر %s تستاهل تجربة" % topic,
        "خليك معايا وأنا أوريك أكتر عن %s" % topic,
    ]
    want = max(3, min(8, int(want or 3)))
    out = []
    while len(out) < want:
        out.append(base[len(out) % len(base)])
    return out


# ---------------------------------------------------------------------------
# مسار اللقطات الحقيقية (BigModel): تنزيل + قص العلامة + crossfade + نص عربي
# ---------------------------------------------------------------------------
CLIP_W, CLIP_H, CLIP_FPS = 1280, 720, 30
CLIP_CROP = "1140:641:0:0"          # علامة "AI生成" في الركن


def _caption_png(text, out, title=False):
    """صورة شفافة فوق الفيديو بالنص العربي — Pillow مش drawtext (تشكيل عربي مضمون)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception as exc:  # noqa: BLE001
        log("PIL missing:", type(exc).__name__)
        return False
    font_file = os.environ.get("CLIP_FONT", "")
    if not font_file or not os.path.exists(font_file):
        try:
            import videomake  # noqa: PLC0415
            font_file = videomake.font_path()
        except Exception:  # noqa: BLE001
            font_file = ""
    if not font_file or not os.path.exists(font_file):
        return False
    text = (text or "").strip()
    if not text:
        return False
    try:
        import videomake  # noqa: PLC0415
        text = videomake._shaped(text)
    except Exception:  # noqa: BLE001
        pass
    img = Image.new("RGBA", (CLIP_W, CLIP_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    size = 34 if title else 46
    font = ImageFont.truetype(font_file, size)
    width = draw.textlength(text, font=font)
    if width > CLIP_W * 0.9:
        while size > 24 and width > CLIP_W * 0.9:
            size -= 4
            font = ImageFont.truetype(font_file, size)
            width = draw.textlength(text, font=font)
    if title:
        x, y = 46, 40
        draw.rectangle([x - 16, y - 8, x + width + 16, y + size + 12], fill=(0, 0, 0, 130))
    else:
        x, y = (CLIP_W - width) / 2, CLIP_H - size - 64
        draw.rectangle([x - 18, y - 8, x + width + 18, y + size + 12], fill=(0, 0, 0, 140))
    draw.text((x, y), text, font=font, fill=(255, 255, 255, 245))
    img.save(out)
    return True


def compose_clips(clips, captions, out_path, duration, title=""):
    """قص العلامة + crossfade + النص العربي + fade — بترجّع True لو الملف اتكتب."""
    n = len(clips)
    if not n:
        return False
    fade = 0.25
    seg = (duration + fade * (n - 1)) / n
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for path in clips:
        cmd += ["-i", path]
    overlays = []
    if title:
        tp = os.path.join(WORK, "cap_title.png")
        if _caption_png(title, tp, title=True):
            overlays.append((tp, 0.2, max(0.6, duration - 0.4)))
    for i, cap in enumerate(captions[:n]):
        cp = os.path.join(WORK, "cap_%d.png" % i)
        if not _caption_png(cap, cp):
            continue
        start = max(0.0, i * (seg - fade) + 0.15)
        end = duration - 0.3 if i == n - 1 else min(duration, (i + 1) * (seg - fade) + fade - 0.1)
        overlays.append((cp, start, end))
    for png, _s, _e in overlays:
        cmd += ["-loop", "1", "-i", png]
    graph = []
    for i in range(n):
        graph.append("[%d:v]trim=0:%.3f,setpts=PTS-STARTPTS,crop=%s,scale=%d:%d:flags=lanczos,"
                     "setsar=1,fps=%d,format=yuv420p[v%d]" % (i, seg, CLIP_CROP, CLIP_W, CLIP_H, CLIP_FPS, i))
    cur = "v0"
    for i in range(1, n):
        nxt = "x%d" % i
        graph.append("[%s][v%d]xfade=transition=fade:duration=%.3f:offset=%.3f[%s]"
                     % (cur, i, fade, i * (seg - fade), nxt))
        cur = nxt
    for j, (_png, start, end) in enumerate(overlays):
        nxt = "o%d" % j
        graph.append("[%s][%d:v]overlay=0:0:enable='between(t,%.2f,%.2f)'[%s]"
                     % (cur, n + j, start, end, nxt))
        cur = nxt
    graph.append("[%s]fade=t=in:st=0:d=0.3,fade=t=out:st=%.2f:d=0.4[vout]"
                 % (cur, max(0.0, duration - 0.5)))
    cmd += ["-filter_complex", ";\n".join(graph), "-map", "[vout]",
            "-t", "%.3f" % duration, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-an", out_path]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        log("compose failed:", (proc.stderr or "")[-600:])
        return False
    return os.path.exists(out_path) and os.path.getsize(out_path) > 20000


def _run_clips_job(job, job_id, clips, caption):
    """جوب لقطات حقيقية: تنزيل اللقطات → تركيب → إرجاع MP4 للبوت."""
    os.makedirs(WORK, exist_ok=True)
    seconds = int(job.get("clip_seconds") or job.get("target") or 10)
    seconds = max(5, min(60, seconds))
    title = (job.get("clip_title") or job.get("topic") or "")[:70]
    caps = job.get("clip_captions") or []
    paths = []
    for i, url in enumerate(clips):
        dest = os.path.join(WORK, "clip%d.mp4" % i)
        try:
            _download(url, dest)
            log("clip", i, os.path.getsize(dest), "bytes")
            paths.append(dest)
        except Exception as exc:  # noqa: BLE001
            log("clip download failed", i, type(exc).__name__, str(exc)[:120])
    if not paths:
        post_result(job_id, "failed", error="مفيش لقطات اتنزلت")
        return 1
    out = os.path.join(WORK, "final.mp4")
    if not compose_clips(paths, caps, out, seconds, title=title):
        post_result(job_id, "failed", error="التركيب فشل")
        return 1
    report = {"engine": "bigmodel", "clips": len(paths), "seconds": round(time.time() - STARTED, 1),
              "mb": round(os.path.getsize(out) / 1048576, 2), "target": seconds}
    log("clips job done:", json.dumps(report, ensure_ascii=False))
    post_result(job_id, "done", report=report, mp4=out, caption=caption or title)
    return 0


def run_job(job):
    job_id = job["id"]
    clips = job.get("clips") or []
    if clips:
        log("clips job:", job_id, len(clips), "clips")
        return _run_clips_job(job, job_id, clips, job.get("caption") or "")
    topic = job.get("topic") or "فكرة سريعة"
    script = (job.get("script") or "").strip()
    if not script:
        script = make_script(topic, job.get("target")) or topic
    voice = job.get("voice") or "ar-EG-ShakirNeural"
    rate = job.get("rate") or "-12%"
    caption = job.get("caption") or ""
    if not caption:
        caption = make_caption(topic)
    os.makedirs(WORK, exist_ok=True)
    log("job", job_id, "topic:", topic)
    if job.get("force_kb"):
        log("force kenburns")
        return _fail_or_kenburns(job, job_id, WORK, caption, "forced kenburns")

    times = job.get("voice_times") or []
    if times:
        lines = [t.get("text", "") for t in times]
    else:
        lines = cine.split_script(script, cine.scene_plan(job.get("target"), bool(job.get("fast"))))
    log("lines:", len(lines))
    if len(lines) < 3:
        want = cine.scene_plan(job.get("target"), bool(job.get("fast")))
        script = "\n".join(_fallback_lines(topic, want))
        lines = cine.split_script(script, want)
        job["script"] = script
        log("script fallback:", len(lines), "lines for", topic)
    if len(lines) < 3:
        return _fail_or_kenburns(job, job_id, WORK, caption,
                                 "السكربت قصير أوي (%d سطر)" % len(lines))

    durations = []
    engines = set()
    pre = job.get("voice_url") or ""
    used_prebuilt = False
    if pre and len(times) == len(lines):
        try:
            vpath = os.path.join(WORK, "voice.wav")
            _download(pre, vpath)
            for i, t in enumerate(times):
                mp3 = os.path.join(WORK, "v%d.mp3" % i)
                cine._run([cine.ffmpeg_exe(), "-v", "error", "-y",
                           "-ss", "%.2f" % float(t.get("start", 0)),
                           "-to", "%.2f" % float(t.get("end", 0)),
                           "-i", vpath, "-c:a", "libmp3lame", "-b:a", "128k", mp3])
                durations.append(cine.media_dur(mp3))
            engines.add("gemini-prebuilt")
            used_prebuilt = True
            log("voice: prebuilt", round(sum(durations), 1), "s")
        except Exception as exc:  # noqa: BLE001
            log("prebuilt voice failed:", type(exc).__name__, str(exc)[:150])
            durations = []
            engines = set()
    if not used_prebuilt:
        # نداء Gemini واحد للفيلم كله + تقسيمه على الصمت؛ لو فشل نرجع للسطر سطر.
        try:
            import voice_single  # noqa: PLC0415
            voice_all = os.path.join(WORK, "voice_all.mp3")
            if _gemini_say("\n".join(lines), voice_all):
                durations = voice_single.split_by_silence(voice_all, lines, WORK)
                engines.add("gemini-single")
                log("voice: نداء واحد ->", len(durations), "مقطع")
        except Exception as exc:  # noqa: BLE001
            log("single-call voice failed:", type(exc).__name__, str(exc)[:150])
            durations = []
        if len(durations) != len(lines):
            # بديل: نداء edge واحد للنص كله بنفس الصوت + تقسيم على الصمت.
            mp3_all = os.path.join(WORK, "voice_all_edge.mp3")
            if _edge_single("\n".join(lines), voice, rate, mp3_all):
                try:
                    durations = voice_single.split_by_silence(mp3_all, lines, WORK)
                    engines.add("edge-single")
                    log("voice: edge نداء واحد ->", len(durations), "مقطع")
                except Exception as exc:  # noqa: BLE001
                    log("edge single split failed:", type(exc).__name__, str(exc)[:150])
                    durations = []
        if len(durations) != len(lines):
            # قاعدة صارمة: مفيش فيديو بصوت مختلط. لو كل نداءات الصوت الواحد فشلت،
            # الجوب يفشل ويتعاد بدل ما يتبعت صوت بيغيّر بين السطور.
            return _fail_or_kenburns(job, job_id, WORK, caption,
                                     "الصوت: نداء واحد فشل")
    voice_seconds = round(time.time() - STARTED, 1)
    log("voice done:", voice_seconds, "s via", ",".join(sorted(engines)))

    catalog = cine.load_catalog()
    try:
        video, scenes = cine.build(script, topic, catalog, WORK, voice_lines=durations,
                                   log=lambda m: log("cine:", m),
                                   target=job.get("target") or None,
                                   fast=bool(job.get("fast")))
    except Exception as exc:  # noqa: BLE001
        log("render failed:", type(exc).__name__, str(exc)[:300])
        return _fail_or_kenburns(job, job_id, WORK, caption,
                                 "الرندر فشل: %s" % str(exc)[:200])
    log("render done:", round(time.time() - STARTED, 1), "s")

    parts = []
    for s in scenes:
        wav = os.path.join(WORK, "a%d.wav" % s["i"])
        cine.fit_audio(os.path.join(WORK, "v%d.mp3" % s["i"]), s["dur"], wav)
        parts.append(wav)
    alist = os.path.join(WORK, "alist.txt")
    with open(alist, "w") as fh:
        for item in parts:
            fh.write("file '%s'\n" % item)
    audio = os.path.join(WORK, "voice.m4a")
    cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", alist,
               "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2", audio])
    mp4 = os.path.join(WORK, "final.mp4")
    cine.mux(video, audio, mp4)

    ok, problems, metrics = cine.verify(mp4, scenes, WORK, log=lambda m: log("gate:", m))
    report = {"ok": ok, "problems": problems, "scenes": metrics,
              "voice": ",".join(sorted(engines)), "voice_seconds": voice_seconds,
              "seconds": round(time.time() - STARTED, 1),
              "mb": round(os.path.getsize(mp4) / 1048576, 2)}
    log("gate:", json.dumps(report, ensure_ascii=False)[:400])
    if not ok:
        post_result(job_id, "failed", report=report,
                    error="بوابة الجودة راسبة: " + "; ".join(problems[:3]))
        return 1
    post_result(job_id, "done", report=report, mp4=mp4, caption=caption)
    return 0


def main():
    if not APP_URL or not APP_KEY:
        log("APP_URL/APP_KEY مش مضبوطين")
        return 2
    manual = manual_job()
    if manual:
        log("manual job:", manual["id"], "target:", manual.get("target"), "fast:", manual.get("fast"))
        return run_job(manual)
    try:
        job = get_pending()
    except Exception as exc:  # noqa: BLE001
        log("pending check failed:", type(exc).__name__, str(exc)[:200])
        return 2
    if not job:
        log("مفيش جوب مستني")
        return 0
    return run_job(job)


if __name__ == "__main__":
    sys.exit(main())
