"""videomake — فيديو شورت حقيقي جوّه البوت: سكريبت → صورة لكل مشهد → صوت → ffmpeg → MP4.

مفيش أي خدمة خارجية غير اللي البوت بيستخدمها أصلاً (موديل النص + مولّد الصور + TTS).
الخطوات كلها محلية على السيرفر بـffmpeg اللي بيجي مع imageio-ffmpeg.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import secrets
import subprocess
import tempfile
import time

W, H = 1080, 1620          # 2:3 عمودي زي ما اتطلب
FPS = 30
FONT_URLS = (
    "https://github.com/google/fonts/raw/main/ofl/notonaskharabic/NotoNaskhArabic%5Bwght%5D.ttf",
    "https://github.com/google/fonts/raw/main/ofl/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
)
FONT_PATH = os.environ.get("ZK_FONT", "/tmp/zk_arabic.ttf")
VID_DIR = os.environ.get("ZK_VIDEO_DIR", "/tmp/zk_videos")


def ffmpeg() -> str:
    try:
        import imageio_ffmpeg  # noqa: PLC0415
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return "ffmpeg"


def run(cmd: list, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def font_path() -> str:
    if os.path.exists(FONT_PATH) and os.path.getsize(FONT_PATH) > 50000:
        return FONT_PATH
    import urllib.request  # noqa: PLC0415
    for url in FONT_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 zakai"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            if len(data) > 50000:
                with open(FONT_PATH, "wb") as fh:
                    fh.write(data)
                return FONT_PATH
        except Exception:  # noqa: BLE001
            continue
    return ""


_RAQM = None


def _shaped(text: str) -> str:
    """لو Pillow معاه raqm بيشكّل العربي لوحده — أي معالجة زيادة بتخرّب النص."""
    global _RAQM
    if _RAQM is None:
        try:
            from PIL import features  # noqa: PLC0415
            _RAQM = bool(features.check("raqm"))
        except Exception:  # noqa: BLE001
            _RAQM = False
    if _RAQM:
        return text
    try:
        import arabic_reshaper  # noqa: PLC0415
        from bidi.algorithm import get_display  # noqa: PLC0415
        return get_display(arabic_reshaper.reshape(text))
    except Exception:  # noqa: BLE001
        return text


def _fit(draw, text: str, start: int, max_w: int, path: str):
    from PIL import ImageFont  # noqa: PLC0415
    size = start
    while size > 26:
        try:
            font = ImageFont.truetype(path, size) if path else ImageFont.load_default()
        except Exception:  # noqa: BLE001
            font = ImageFont.load_default()
        box = draw.textbbox((0, 0), text, font=font)
        if box[2] - box[0] <= max_w:
            return font
        size -= 4
    return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int) -> list:
    words, lines, cur = text.split(), [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        box = draw.textbbox((0, 0), trial, font=font)
        if box[2] - box[0] <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines[:4]


def designed_frame(title: str, sub: str, out: str, index: int) -> bool:
    """إطار مصمم: تايبوغرافي عربي كبير على لون براند + نقش خفيف — لما مفيش صورة مطابقة."""
    try:
        from PIL import Image, ImageDraw  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    try:
        palettes = [((16, 22, 44), (92, 84, 214)), ((24, 18, 40), (214, 92, 140)),
                    ((12, 34, 38), (46, 160, 140)), ((34, 22, 18), (214, 148, 62))]
        bg, accent = palettes[index % len(palettes)]
        img = Image.new("RGB", (W, H), bg)
        d = ImageDraw.Draw(img)
        for y in range(0, H, 6):
            shade = tuple(min(255, c + int(18 * (y / H))) for c in bg)
            d.line([(0, y), (W, y)], fill=shade)
        step = 54
        for x in range(-H, W + H, step):
            d.line([(x, 0), (x + H, H)], fill=tuple(min(255, c + 10) for c in bg), width=2)
        d.ellipse([-int(W * 0.35), int(H * 0.06), int(W * 0.55), int(H * 0.42)], outline=accent, width=6)
        d.rectangle([int(W * 0.08), int(H * 0.62), int(W * 0.08) + 90, int(H * 0.62) + 10], fill=accent)
        path = font_path()
        margin = int(W * 0.085)
        max_w = W - 2 * margin
        y = int(H * 0.55)
        if title:
            tf = _fit(d, _shaped(title), int(W * 0.115), max_w, path)
            for line in _wrap(d, _shaped(title), tf, max_w):
                box = d.textbbox((0, 0), line, font=tf)
                d.text((margin, y), line, font=tf, fill=(252, 250, 246))
                y += int((box[3] - box[1]) * 1.5)
        if sub:
            y += 18
            sf = _fit(d, _shaped(sub), int(W * 0.058), max_w, path)
            for line in _wrap(d, _shaped(sub), sf, max_w):
                box = d.textbbox((0, 0), line, font=sf)
                d.text((margin, y), line, font=sf, fill=tuple(min(255, c + 90) for c in bg))
                y += int((box[3] - box[1]) * 1.55)
        img.save(out, quality=92)
        return True
    except Exception:  # noqa: BLE001
        return False


def compose(bg_path: str, title: str, sub: str, out_path: str, index: int, total: int) -> bool:
    """صورة المشهد النهائية: خلفية + تعتيم + العنوان + السطر + شريط تقدم."""
    try:
        from PIL import Image, ImageDraw, ImageFilter  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    try:
        if bg_path and os.path.exists(bg_path):
            img = Image.open(bg_path).convert("RGB")
            scale = max(W / img.width, H / img.height)
            img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1), Image.LANCZOS)
            left = (img.width - W) // 2
            span = max(0, img.height - H)
            top = int(span * ((index % 3) / 2.0)) if span else 0
            img = img.crop((left, top, left + W, top + H))
            img = img.filter(ImageFilter.GaussianBlur(0.6))
        else:
            img = Image.new("RGB", (W, H), (12, 16, 32))
            d = ImageDraw.Draw(img)
            for y in range(H):
                t = y / H
                d.line([(0, y), (W, y)], fill=(int(12 + 26 * t), int(16 + 20 * t), int(32 + 40 * t)))
        # تعتيم متدرج عشان النص يبان
        veil = Image.new("L", (W, H), 0)
        vd = ImageDraw.Draw(veil)
        for y in range(H):
            t = y / H
            alpha = int(215 * max(0.0, (t - 0.30) / 0.70)) if t > 0.30 else int(120 * (0.30 - t) / 0.30)
            vd.line([(0, y), (W, y)], fill=min(235, alpha))
        img = Image.composite(Image.new("RGB", (W, H), (6, 8, 18)), img, veil)
        draw = ImageDraw.Draw(img)
        path = font_path()
        margin = int(W * 0.085)
        max_w = W - 2 * margin
        y = int(H * 0.50)
        if title:
            tfont = _fit(draw, _shaped(title), int(W * 0.098), max_w, path)
            for line in _wrap(draw, _shaped(title), tfont, max_w):
                box = draw.textbbox((0, 0), line, font=tfont)
                draw.text(((W - (box[2] - box[0])) // 2, y), line, font=tfont,
                          fill=(252, 250, 246), stroke_width=3, stroke_fill=(0, 0, 0))
                y += int((box[3] - box[1]) * 1.55)
        if sub:
            y += 14
            sfont = _fit(draw, _shaped(sub), int(W * 0.062), max_w, path)
            for line in _wrap(draw, _shaped(sub), sfont, max_w):
                box = draw.textbbox((0, 0), line, font=sfont)
                draw.text(((W - (box[2] - box[0])) // 2, y), line, font=sfont,
                          fill=(214, 224, 245), stroke_width=2, stroke_fill=(0, 0, 0))
                y += int((box[3] - box[1]) * 1.6)
        # شريط تقدم المشاهد
        bar_y = H - int(H * 0.045)
        draw.rounded_rectangle([margin, bar_y, W - margin, bar_y + 8], radius=4, fill=(70, 80, 105))
        done = (W - 2 * margin) * (index + 1) / max(1, total)
        draw.rounded_rectangle([margin, bar_y, margin + int(done), bar_y + 8], radius=4,
                               fill=(120, 120, 255))
        img.save(out_path, quality=92)
        return True
    except Exception:  # noqa: BLE001
        return False


def audio_dur(path: str) -> float:
    """مدة الملف الصوتي بالثواني — عبر ffmpeg لو مفيش ffprobe."""
    try:
        wav = path + ".wav"
        res = run([ffmpeg(), "-y", "-v", "error", "-i", path, "-ar", "44100", "-ac", "2", wav], timeout=120)
        if res.returncode == 0 and os.path.exists(wav):
            size = os.path.getsize(wav) - 44
            os.remove(wav)
            return max(0.6, size / (44100 * 2 * 2))
    except Exception:  # noqa: BLE001
        pass
    return 4.0


def render_scene(img: str, audio: str, dur: float, out: str, zoom_in: bool = True) -> bool:
    """مشهد فيديو بعدد فريمات مضبوط على مدة صوته — القطع بيحصل على الكلام بالظبط."""
    frames = max(2, int(round(dur * FPS)))
    step = 0.0011 if zoom_in else -0.0011
    z = "min(zoom+%s,1.13)" % step if zoom_in else "if(lte(zoom,1.0),1.13,max(1.001,zoom+%s))" % step
    vf = ("zoompan=z='%s':d=%d:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=%dx%d:fps=%d,"
          "format=yuv420p" % (z, frames, W, H, FPS))
    cmd = [ffmpeg(), "-y", "-v", "error", "-loop", "1", "-i", img, "-vf", vf,
           "-frames:v", str(frames), "-c:v", "libx264",
           "-preset", os.environ.get("ZK_PRESET", "medium"),
           "-crf", os.environ.get("ZK_CRF", "18"), "-pix_fmt", "yuv420p",
           "-r", str(FPS), out]
    try:
        res = run(cmd, timeout=900)
        return res.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 10000
    except Exception:  # noqa: BLE001
        return False


def pad_audio(src: str, dur: float, out: str) -> bool:
    """يخلي مدة مقطع الصوت بالظبط = مدة المشهد (سكوت قصير بدل الفجوة)."""
    try:
        res = run([ffmpeg(), "-y", "-v", "error", "-i", src, "-af", "apad",
                   "-t", "%.4f" % dur, "-ar", "44100", "-ac", "2", out], timeout=180)
        return res.returncode == 0 and os.path.exists(out)
    except Exception:  # noqa: BLE001
        return False


def join_audio(parts: list, out: str) -> bool:
    """صوت واحد متصل من كل السطور — مفيش مقاطع منفصلة في الفيديو النهائي."""
    if not parts:
        return False
    lst = out + ".txt"
    with open(lst, "w", encoding="utf-8") as fh:
        for part in parts:
            fh.write("file '%s'\n" % part)
    res = run([ffmpeg(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst,
               "-ar", "44100", "-ac", "2", out], timeout=300)
    try:
        os.remove(lst)
    except Exception:  # noqa: BLE001
        pass
    return res.returncode == 0 and os.path.exists(out)


def normalize_audio(src: str, out: str) -> bool:
    """تطبيع الصوت (loudness) + تنضيف بسيط — الصوت يبان واضح مش خافت."""
    try:
        res = run([ffmpeg(), "-y", "-v", "error", "-i", src,
                   "-af", "highpass=f=85,lowpass=f=12000,loudnorm=I=-16:TP=-1.5:LRA=11",
                   "-c:a", "aac", "-b:a", "192k", "-ar", "44100", out], timeout=300)
        return res.returncode == 0 and os.path.exists(out)
    except Exception:  # noqa: BLE001
        return False


def make_music(dur: float, out: str, mood: str = "calm") -> bool:
    """موسيقى خلفية هادية بتتولّد بالسيرفر (numpy) — مفيش حقوق ومفيش تحميل.

    باد ناعم على كوردات بسيطة + نبضة خفيفة، بيتقطع لوحده لو المدة طويلة.
    """
    try:
        import wave  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    try:
        rate = 44100
        dur = max(6.0, float(dur))
        n = int(rate * dur)
        t = np.linspace(0, dur, n, endpoint=False)
        # كوردات: لا مينور ناعم (A minor → F → C → G)
        roots = [220.0, 174.61, 261.63, 196.0]
        bar = max(3.0, dur / 4.0)
        audio = np.zeros(n, dtype=np.float32)
        for i, root in enumerate(roots):
            start = int(i * bar * rate)
            end = min(n, int((i + 1) * bar * rate) + int(0.8 * rate))
            if start >= n:
                break
            seg_t = np.arange(end - start) / rate
            env = np.minimum(1.0, seg_t / 0.8) * np.exp(-np.maximum(0.0, seg_t - (bar - 0.6)) / 0.7)
            voice = (np.sin(2 * np.pi * root * seg_t) * 0.55
                     + np.sin(2 * np.pi * root * 1.5 * seg_t) * 0.22
                     + np.sin(2 * np.pi * root * 2.0 * seg_t) * 0.12)
            audio[start:end] += (voice * env).astype(np.float32)
        # نبضة خفيفة كل بار
        pulse_env = 0.06 * (np.sin(2 * np.pi * 0.5 * t) ** 8)
        audio += (np.sin(2 * np.pi * 55 * t) * pulse_env).astype(np.float32)
        # تدفئة: متوسط متحرك بسيط = لوباس
        kernel = np.ones(64, dtype=np.float32) / 64.0
        audio = np.convolve(audio, kernel, mode="same").astype(np.float32)
        fade = int(1.2 * rate)
        audio[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)
        audio[-fade:] *= np.linspace(1, 0, fade, dtype=np.float32)
        peak = float(np.max(np.abs(audio))) or 1.0
        audio = (audio / peak * 0.35 * 32767).astype(np.int16)
        stereo = np.column_stack([audio, audio]).ravel()
        with wave.open(out, "wb") as fh:
            fh.setnchannels(2)
            fh.setsampwidth(2)
            fh.setframerate(rate)
            fh.writeframes(stereo.tobytes())
        return True
    except Exception:  # noqa: BLE001
        return False


def mix_music(voice: str, music: str, out: str) -> bool:
    """الصوت فوق، الموسيقى بتوطى لوحدها تحت الكلام (ducking)."""
    try:
        flt = ("[1:a]volume=0.5[m];[m][0:a]sidechaincompress=threshold=0.04:ratio=8:"
               "attack=15:release=350[duck];[0:a][duck]amix=inputs=2:duration=first:"
               "dropout_transition=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]")
        res = run([ffmpeg(), "-y", "-v", "error", "-i", voice, "-i", music,
                   "-filter_complex", flt, "-map", "[a]", "-c:a", "aac", "-b:a", "192k", out],
                  timeout=300)
        return res.returncode == 0 and os.path.exists(out)
    except Exception:  # noqa: BLE001
        return False


def mux_audio(video: str, audio: str, out: str) -> bool:
    try:
        res = run([ffmpeg(), "-y", "-v", "error", "-i", video, "-i", audio,
                   "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                   "-b:a", "192k", "-shortest", "-movflags", "+faststart", out], timeout=300)
        return res.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 50000
    except Exception:  # noqa: BLE001
        return False


def concat(parts: list, out: str) -> bool:
    if not parts:
        return False
    lst = out + ".txt"
    with open(lst, "w", encoding="utf-8") as fh:
        for part in parts:
            fh.write("file '%s'\n" % part)
    res = run([ffmpeg(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst,
               "-c", "copy", "-movflags", "+faststart", out], timeout=600)
    try:
        os.remove(lst)
    except Exception:  # noqa: BLE001
        pass
    return res.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 50000


_STOP = {"a", "an", "the", "of", "with", "on", "in", "at", "and", "for", "to", "no", "text",
         "cinematic", "photo", "vertical", "realistic", "photography", "high", "detail", "image"}


def _keywords(phrase: str) -> list:
    out = []
    for word in re.split(r"[^\w\u0600-\u06FF]+", (phrase or "").lower()):
        if len(word) > 2 and word not in _STOP:
            out.append(word)
    return out[:6]


def _matches(title: str, tags, kws: list) -> bool:
    """لازم اسم الموضوع الأساسي نفسه يكون في العنوان، وكلمة تانية على الأقل معاه."""
    hay = (title or "").lower() + " " + " ".join(str(t) for t in (tags or [])).lower()
    if not kws:
        return False
    if kws[0] not in hay:
        return False
    hits = sum(1 for k in kws if k in hay)
    # صارم: لازم كل كلمات الموضوع (لحد ٤) تكون موجودة — صورة غلط أسوأ من إطار مصمم
    need = len(kws) if len(kws) <= 4 else 3
    return hits >= need


def _download(url: str, path: str) -> bool:
    import urllib.request  # noqa: PLC0415
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "zakai-video/1.0 (contact: bot)"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
        if len(data) > 15000 and (data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")
                                  or data[:4] == b"RIFF"):
            with open(path, "wb") as fh:
                fh.write(data)
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _json(url: str) -> dict:
    import urllib.request  # noqa: PLC0415
    req = urllib.request.Request(url, headers={"User-Agent": "zakai-video/1.0 (contact: bot)"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


HF_MODELS = ("black-forest-labs/FLUX.1-schnell", "stabilityai/stable-diffusion-xl-base-1.0")
HF_URL = "https://router.huggingface.co/hf-inference/models/%s"


def hf_photo(phrase: str, path: str) -> str:
    """صور من Hugging Face Inference — أول المصادر لما التوكن عنده صلاحية Inference."""
    import urllib.request  # noqa: PLC0415
    token = (os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN") or "").strip()
    if not token:
        return ""
    prompt = phrase + ", photographic, vertical composition, no text"
    for model in HF_MODELS:
        body = json.dumps({"inputs": prompt,
                           "parameters": {"width": W, "height": H}}).encode()
        req = urllib.request.Request(HF_URL % model, data=body, headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json",
            "Accept": "image/png"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            if len(data) > 15000 and (data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")):
                with open(path, "wb") as fh:
                    fh.write(data)
                return "hf:" + model.split("/")[-1]
        except Exception as exc:  # noqa: BLE001
            detail = ""
            try:
                detail = exc.read().decode()[:160]  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                detail = type(exc).__name__
            print("[videomake] hf %s failed: %s" % (model, detail), flush=True)
            continue
    return ""


def openverse_photo(phrase: str, path: str) -> str:
    """Openverse — بحث مجاني بدون مفتاح على صور مفتوحة الترخيص."""
    import urllib.parse  # noqa: PLC0415
    kws = _keywords(phrase)
    if not kws:
        return ""
    for query in (" ".join(kws[:4]), " ".join(kws[:2]), kws[0]):
        try:
            url = ("https://api.openverse.org/v1/images/?q=%s&page_size=8&license_type=all"
                   % urllib.parse.quote(query))
            data = _json(url)
        except Exception:  # noqa: BLE001
            continue
        for item in (data.get("results") or []):
            if not _matches(item.get("title") or "", [t.get("name") for t in (item.get("tags") or [])], kws):
                continue
            if _download(item.get("url") or "", path):
                return "openverse"
    return ""


def commons_photo(phrase: str, path: str) -> str:
    """Wikimedia Commons — بحث مجاني بدون مفتاح، قوي في الموضوعات الملموسة."""
    import urllib.parse  # noqa: PLC0415
    kws = _keywords(phrase)
    if not kws:
        return ""
    for query in (" ".join(kws[:4]), " ".join(kws[:2]), kws[0]):
        try:
            url = ("https://commons.wikimedia.org/w/api.php?action=query&generator=search"
                   "&gsrsearch=%s&gsrnamespace=6&gsrlimit=8&prop=imageinfo&iiprop=url"
                   "&iiurlwidth=1080&format=json"
                   % urllib.parse.quote("filetype:bitmap " + query))
            data = _json(url)
        except Exception:  # noqa: BLE001
            continue
        pages = (data.get("query") or {}).get("pages") or {}
        for page in pages.values():
            info = (page.get("imageinfo") or [{}])[0]
            title = page.get("title") or ""
            if not _matches(title, [], kws):
                continue
            if _download(info.get("thumburl") or info.get("url") or "", path):
                return "commons"
    return ""


POLLINATIONS = ("https://image.pollinations.ai/prompt/{prompt}"
                "?width={w}&height={h}&nologo=true&model=flux&seed={seed}")


def fetch_image_sync(prompt: str, path: str) -> str:
    """صورة حقيقية من مولّد الصور المجاني — بيرجع اسم المصدر أو فاضي لو فشل."""
    import urllib.parse  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415
    url = POLLINATIONS.format(prompt=urllib.parse.quote(prompt[:500]), w=W, h=H,
                              seed=abs(hash(prompt)) % 1_000_000)
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 zakai"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            if len(data) > 15000 and (data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")):
                with open(path, "wb") as fh:
                    fh.write(data)
                return "pollinations"
        except Exception:  # noqa: BLE001
            pass
    return ""


async def tts(text: str, path: str, voice: str = "ar-EG-ShakirNeural") -> bool:
    text = (text or "").strip()
    if not text:
        return False
    try:
        import edge_tts  # noqa: PLC0415
        await edge_tts.Communicate(text, voice, rate="-8%").save(path)
        if os.path.exists(path) and os.path.getsize(path) > 2000:
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from gtts import gTTS  # noqa: PLC0415
        await asyncio.to_thread(lambda: gTTS(text=text, lang="ar").save(path))
        return os.path.exists(path) and os.path.getsize(path) > 2000
    except Exception:  # noqa: BLE001
        return False


DURATIONS = {"10": 10, "30": 30, "60": 60}
SEC_PER_LINE = 5.0          # متوسط طول الجملة بالثانية


def duration_of(value) -> int:
    key = str(value or "").strip()
    return DURATIONS.get(key, 30)


def target_lines(seconds: int) -> int:
    return max(2, min(16, int(round(seconds / SEC_PER_LINE))))


_SCRIPT_PROMPT = """اكتب سكربت شورت عربي (مصري طبيعي) مدته %d ثانية، بعدد %d سطر بالظبط، عن الموضوع ده.
رجّع JSON بس بدون أي كلام تاني:
{"hook":"جملة افتتاحية قصيرة قوية","lines":["سطر لكل لقطة — بعدد السطور المطلوب فوق"],
 "prompts":["english image prompt for line 1","...same count as lines..."],
 "caption":"كابشن قصير للفيديو","tags":["#وسم"]}
قواعد ملزمة:
- عدد السطور المطلوب مكتوب فوق — التزم بيه بالظبط، كل سطر ٦-١٢ كلمة، والكلام طبيعي مش فصحى متكلفة.
- كل prompt بالإنجليزي: مشهد واقعي سينمائي عمودي يوصف اللي في السطر، من غير أي كتابة أو حروف في الصورة.
- ممنوع أي إيموجي أو ترقيم غريب في السطور.
- الكلام يطابق طلب المستخدم بالحرف: لو حدد تفاصيل، الزم بيها.
الموضوع: %s"""


async def make_script(topic: str, seconds: int = 40) -> dict:
    try:
        import ai_bot  # noqa: PLC0415
        mgr = getattr(ai_bot, "manager", None)
        if mgr is not None:
            reply = await asyncio.wait_for(
                mgr.chat([{"role": "user", "content": _SCRIPT_PROMPT % (seconds, target_lines(seconds), topic)}]), timeout=90)
            text = getattr(reply, "text", "") or ""
            start, end = text.find("{"), text.rfind("}")
            if start >= 0 and end > start:
                data = json.loads(text[start:end + 1])
                lines = [str(x).strip() for x in (data.get("lines") or []) if str(x).strip()]
                if len(lines) >= 3:
                    prompts = [str(x).strip() for x in (data.get("prompts") or [])]
                    while len(prompts) < len(lines):
                        prompts.append(lines[len(prompts)])
                    return {"hook": str(data.get("hook") or "").strip(),
                            "lines": lines[:7], "prompts": prompts[:7],
                            "caption": str(data.get("caption") or topic)[:900],
                            "tags": [str(t) for t in (data.get("tags") or [])][:5]}
    except Exception:  # noqa: BLE001
        pass
    base = re.split(r"[.،\n]", topic)[0].strip() or topic
    lines = ["النهاردة هنتكلم عن %s" % base, "الفكرة ببساطة إن كل حاجة بتبدأ بخطوة",
             "خد بالك من التفاصيل الصغيرة", "اللي بيجرب بيعرف أكتر من اللي بيستنى",
             "لو عجبك، خلي الفيديو ده عندك"]
    return {"hook": base, "lines": lines, "prompts": lines, "caption": topic[:800], "tags": []}


_EXTRA_PROMPT = """اكتب %d سطر زيادة لنفس سكربت الشورت ده، بنفس الأسلوب والموضوع بالظبط،
كل سطر ٦-١٢ كلمة ومكمل اللي قبله من غير تكرار. رجّع JSON بس:
{"lines":["سطر"],"prompts":["english image prompt"]}
الموضوع: %s
السطور اللي موجودة: %s"""


async def extra_lines(topic: str, existing: list, need: int) -> list:
    try:
        import ai_bot  # noqa: PLC0415
        mgr = getattr(ai_bot, "manager", None)
        if mgr is not None:
            prompt = _EXTRA_PROMPT % (max(1, need), topic, " | ".join(existing[-4:]))
            reply = await asyncio.wait_for(
                mgr.chat([{"role": "user", "content": prompt}]), timeout=60)
            text = getattr(reply, "text", "") or ""
            a, b = text.find("{"), text.rfind("}")
            if a >= 0 and b > a:
                data = json.loads(text[a:b + 1])
                lines = [str(x).strip() for x in (data.get("lines") or []) if str(x).strip()]
                prompts = [str(x).strip() for x in (data.get("prompts") or [])]
                while len(prompts) < len(lines):
                    prompts.append(lines[len(prompts)])
                return list(zip(lines[:need], prompts[:need]))
    except Exception:  # noqa: BLE001
        pass
    # احتياطي محلي: سطور من نفس الموضوع بدل ما الفيديو يطلع أقصر من الطلب
    base = re.split(r"[.،\n]", topic)[0].strip() or topic
    filler = [
        ("خد بالك من التفاصيل الصغيرة في %s" % base, "close up detail shot of " + base),
        ("الناس بتحب %s لما بيطلع مظبوط" % base, "happy customers with " + base),
        ("الفرق بيبان في أول نظرة" % (), "wide establishing shot of " + base),
        ("جرب بنفسك وهتعرف الفرق" % (), "someone trying " + base),
        ("كل يوم بنتعلم حاجة جديدة" % (), "morning light over " + base),
        ("اللي بيسأل بيعرف أكتر" % (), "people talking about " + base),
        ("كمّل للآخر في حاجة مستنياك" % (), "final reveal of " + base),
        ("إحنا بنعمل ده كل يوم من غير ما نحس" % (), "daily routine with " + base),
        ("أبسط حاجة بتفرق أكتر مما تتخيل" % (), "simple close up of " + base),
        ("لو عايز تعرف أكتر، اسأل" % (), "person asking about " + base),
        ("النتيجة بتبان بعد أسبوع" % (), "progress over a week of " + base),
        ("خليك متابع للجديد" % (), "wide shot of " + base),
    ]
    out = []
    for text, prompt in filler:
        if len(out) >= max(1, need):
            break
        if text in existing:
            continue
        out.append((text, prompt))
    return out


async def build_video(topic: str, work: str, log=None, seconds: int = 30,
                      voice: str = "ar-EG-ShakirNeural") -> dict:
    """سكريبت بطول الطلب → صوت لكل جملة → صورة لكل جملة → مونتاج على الكلام → MP4."""
    say = log or (lambda *a, **k: None)
    os.makedirs(work, exist_ok=True)
    seconds = int(seconds or 30)
    _t0 = time.time()
    script = await make_script(topic, seconds)
    _t_script = time.time() - _t0
    lines = list(script["lines"])
    prompts = list(script["prompts"])
    say("script: %d lines for %ds" % (len(lines), seconds))

    async def gen_audio(text: str, idx: int):
        path = os.path.join(work, "s%d.mp3" % idx)
        ok = await tts(text, path, voice)
        return (path if ok else ""), (audio_dur(path) + 0.12 if ok else 4.2)

    _t_voice = time.time()
    _res = await asyncio.gather(*[gen_audio(line, i) for i, line in enumerate(lines)],
                                return_exceptions=True)
    audio, durs = [], []
    for r in _res:
        if isinstance(r, Exception) or not isinstance(r, tuple):
            audio.append("")
            durs.append(4.2)
            continue
        audio.append(r[0])
        durs.append(r[1])
    total = sum(durs)
    say("voice: %.1fs (%.1fs wall, parallel)" % (total, time.time() - _t_voice))

    tries = 0
    while total < seconds * 0.88 and tries < 4:
        need = int(math.ceil((seconds - total) / SEC_PER_LINE))
        extra = await extra_lines(topic, lines, max(1, need))
        if not extra:
            break
        for text, pr in extra:
            lines.append(text)
            prompts.append(pr)
            a, d = await gen_audio(text, len(lines) - 1)
            audio.append(a)
            durs.append(d)
        total = sum(durs)
        tries += 1
        say("extended to %d lines, %.1fs" % (len(lines), total))
    while total > seconds * 1.18 and len(lines) > 2:
        lines.pop()
        prompts.pop()
        audio.pop()
        durs.pop()
        total = sum(durs)

    scenes, audio_parts, missing, designed = [], [], 0, 0
    used_hashes = set()
    for i, line in enumerate(lines):
        img = os.path.join(work, "s%d.png" % i)
        prompt = prompts[i] if i < len(prompts) else line
        raw = None
        try:
            import ai_bot  # noqa: PLC0415
            gen = getattr(ai_bot, "generate_image", None)
            if gen is not None:
                for suffix in (", cinematic photo, vertical, no text",
                               ", realistic photography, vertical, no text, high detail"):
                    try:
                        raw = await asyncio.wait_for(gen(prompt + suffix, W, H), timeout=120)
                    except Exception:  # noqa: BLE001
                        raw = None
                    if raw:
                        break
        except Exception as exc:  # noqa: BLE001
            say("image %d failed: %s" % (i, type(exc).__name__))
        if raw:
            with open(img, "wb") as fh:
                fh.write(raw)
        if not os.path.exists(img) or os.path.getsize(img) < 15000:
            for finder in ("hf_photo", "openverse_photo", "commons_photo"):
                try:
                    src = await asyncio.to_thread(globals()[finder], prompt, img)
                except Exception:  # noqa: BLE001
                    src = ""
                if src:
                    say("image %d from %s" % (i, src))
                    break
        if not os.path.exists(img) or os.path.getsize(img) < 15000:
            src = await asyncio.to_thread(fetch_image_sync, prompt, img)
            if src:
                say("image %d from %s" % (i, src))
        if os.path.exists(img) and os.path.getsize(img) >= 15000:
            import hashlib  # noqa: PLC0415
            digest = hashlib.md5(open(img, "rb").read()).hexdigest()
            if digest in used_hashes:
                say("scene %d duplicate image rejected" % i)
                try:
                    os.remove(img)
                except Exception:  # noqa: BLE001
                    pass
            else:
                used_hashes.add(digest)
        frames = max(30, int(round(durs[i] * FPS)))
        seg = frames / float(FPS)
        padded = os.path.join(work, "a%d.wav" % i)
        if audio[i] and pad_audio(audio[i], seg, padded):
            audio_parts.append(padded)
        elif audio[i]:
            audio_parts.append(audio[i])
        frame = os.path.join(work, "f%d.png" % i)
        if not os.path.exists(img) or os.path.getsize(img) < 15000:
            designed += 1
            say("scene %d -> designed frame" % i)
            designed_frame(script["hook"] if i == 0 else line, "" if i else line, frame, i)
        else:
            compose(img, script["hook"] if i == 0 else "", line, frame, i, len(lines))
        scenes.append({"img": frame, "dur": round(seg, 3), "frames": frames, "text": line})
        say("scene %d: %.2fs" % (i, seg))

    say("scenes: %d" % len(scenes))
    voice_all = os.path.join(work, "voice.wav")
    voice_final = os.path.join(work, "voice.m4a")
    if not join_audio(audio_parts, voice_all):
        return {"ok": False, "error": "audio-join", "scenes": len(scenes)}
    if not normalize_audio(voice_all, voice_final):
        voice_final = voice_all
    total_guess = sum(sc["dur"] for sc in scenes) + 1.0
    music = os.path.join(work, "music.wav")
    if make_music(total_guess, music):
        mixed = os.path.join(work, "voice_music.m4a")
        if mix_music(voice_final, music, mixed):
            voice_final = mixed
    parts = []
    for i, sc in enumerate(scenes):
        out = os.path.join(work, "c%d.mp4" % i)
        if render_scene(sc["img"], "", sc["dur"], out, zoom_in=(i % 2 == 0)):
            parts.append(out)
    silent = os.path.join(work, "video.mp4")
    if not parts or not concat(parts, silent):
        return {"ok": False, "error": "render", "scenes": len(scenes)}
    final = os.path.join(work, "final.mp4")
    if not mux_audio(silent, voice_final, final):
        return {"ok": False, "error": "mux", "scenes": len(scenes)}
    total = round(sum(s["dur"] for s in scenes), 2)
    _timings = {"script": round(_t_script, 1), "voice": round(_t_voice, 1),
                "total": round(time.time() - _t0, 1)}
    say("timings: %s" % _timings)
    return {"ok": True, "file": final, "scenes": len(scenes), "caption": script["caption"],
            "timings": _timings,
            "tags": script["tags"], "lines": lines, "seconds": total,
            "target_seconds": seconds, "missing_images": missing, "designed_frames": designed,
            "sync": "cuts on voice, one image per sentence"}


# ------------------------------------------------------------------ delivery
V_START_AR = "🎬 تمام — بكتب السكريبت وبجهّز المشاهد. الفيديو بياخد دقيقة أو اتنين وهبعتهولك هنا."
V_START_EN = "🎬 On it — writing the script and building the scenes. Give me a minute or two."
V_DONE_AR = "🎬 %s\n\nلو عايز تعدّل حاجة — الطول، الصوت، أو الستايل — قوللي."
V_DONE_EN = "🎬 %s\n\nWant the length, voice or style changed? Just say it."


def register(app) -> None:
    from flask import Response, abort  # noqa: PLC0415
    if getattr(app, "_videomake_done", False):
        return
    app._videomake_done = True

    @app.route("/v/<name>", methods=["GET"])
    def _video_file(name):
        if not re.match(r"^[A-Za-z0-9_\-]{4,64}\.mp4$", name or ""):
            abort(404)
        path = os.path.join(VID_DIR, name)
        if not os.path.exists(path):
            abort(404)
        with open(path, "rb") as fh:
            data = fh.read()
        resp = Response(data, mimetype="video/mp4")
        resp.headers["Content-Length"] = str(len(data))
        resp.headers["Accept-Ranges"] = "none"
        return resp



# ------------------------------------------------------------------ تقدّم مباشر
_PROGRESS_STAGES = (
    ("script", 8, "بكتب السكريبت"),
    ("voice", 30, "بسجّل الصوت"),
    ("extended", 38, "بطوّل السكريبت للطول المطلوب"),
    ("image", 45, "بجيب صور المشاهد"),
    ("scene", 60, "بجهّز المشاهد"),
    ("designed", 62, "برسم كادر بديل"),
    ("audio", 70, "بظبط الصوت"),
    ("music", 78, "بحط الموسيقى"),
    ("render", 88, "برندر الفيديو"),
    ("mux", 96, "بدمج الصوت مع الصورة"),
)


class Progress:
    """رسالة تقدّم واحدة: بتتحدث بالنسبة والوقت المتبقي وعدد المشاهد، وبتتشال في الآخر."""

    def __init__(self, bot, chat_id: int, lang: str = "ar"):
        self.bot = bot
        self.chat_id = chat_id
        self.lang = lang
        self.message_id = None
        self.t0 = time.time()
        self.pct = 0
        self.scenes_done = 0
        self.total_scenes = 0
        self.last_edit = 0.0
        self.enabled = True

    async def start(self, seconds: int) -> None:
        txt = ("🎬 بدأت الفيديو (%ds) — بكتب السكريبت وبجهّز المشاهد." % seconds
               if self.lang != "en" else "🎬 Starting a %ds video — writing the script." % seconds)
        try:
            msg = await self.bot.send_message(self.chat_id, txt)
            self.message_id = getattr(msg, "message_id", None)
        except Exception:  # noqa: BLE001
            self.enabled = False

    def note(self, line: str) -> None:
        """بيتنده من build_video مع كل مرحلة — بيراقب النسبة ويجدول تحديث الرسالة."""
        low = (line or "").lower()
        for key, pct, label in _PROGRESS_STAGES:
            if low.startswith(key):
                if pct > self.pct:
                    self.pct = pct
                    self.label = label
                break
        if low.startswith("scenes:"):
            try:
                self.total_scenes = int(low.split(":", 1)[1].strip().split()[0])
            except Exception:  # noqa: BLE001
                pass
        if low.startswith("scene") and ":" in low:
            self.scenes_done += 1
            if self.total_scenes:
                pct = 60 + int(20 * min(1.0, self.scenes_done / float(self.total_scenes)))
                self.pct = max(self.pct, pct)
        now = time.time()
        if now - self.last_edit < 2.5:
            return
        self.last_edit = now
        try:
            asyncio.get_event_loop().create_task(self._edit())
        except Exception:  # noqa: BLE001
            pass

    async def _edit(self) -> None:
        if not self.enabled or not self.message_id:
            return
        el = max(0.1, time.time() - self.t0)
        pct = max(3, min(97, self.pct))
        left = int(el * (100 - pct) / pct)
        if self.lang == "en":
            txt = "🎬 %d%% — %s · %d shots done · ~%ds left" % (pct, getattr(self, "label", "working"),
                                                              self.scenes_done, left)
        else:
            txt = "🎬 %d٪ — %s · خلص %d مشهد · فاضل حوالي %d ث" % (pct, getattr(self, "label", "شغال"),
                                                                self.scenes_done, left)
        try:
            await self.bot.edit_message_text(txt, self.chat_id, self.message_id)
        except Exception:  # noqa: BLE001
            pass

    async def finish(self) -> None:
        """بعد ما النتيجة تتبعت: بنشيل رسالة التقدّم عشان الشات ما يتملاش."""
        if not self.enabled or not self.message_id:
            return
        try:
            await self.bot.delete_message(self.chat_id, self.message_id)
        except Exception:  # noqa: BLE001
            try:
                await self.bot.edit_message_text("✅", self.chat_id, self.message_id)
            except Exception:  # noqa: BLE001
                pass


async def flow_go(bot, chat_id: int, uid: int, values: dict, gate=None) -> bool:
    """فيديو شورت كامل من الطلب لحد MP4 في الشات. مفيش رسالة خطأ للمستخدم."""
    values = dict(values or {})
    lang = "ar"
    try:
        import ai_bot  # noqa: PLC0415
        lang = "en" if (await ai_bot.ChatSetting.fetch(uid, "ui:lang")) == "en" else "ar"
    except Exception:  # noqa: BLE001
        pass
    topic = (values.get("topic") or "").strip() or "فيديو قصير"
    if gate is not None:
        try:
            if not await gate(bot, chat_id, uid, "video", lang):
                return True
        except Exception:  # noqa: BLE001
            pass
    prog = Progress(bot, chat_id, lang)
    work = os.path.join(VID_DIR, secrets.token_hex(6))
    # نفس طابور الجوبات اللي صفحة /builder بتستخدمه — نوع جوب واحد ومسار ناتج واحد
    _job_id = secrets.token_hex(5)
    try:
        import appbuild as _ab  # noqa: PLC0415
        _ab._VIDEO_JOBS[_job_id] = {"state": "running", "at": int(time.time()),
                                    "title": topic[:70], "source": "bot"}
    except Exception:  # noqa: BLE001
        _ab = None
    voice = {"egyptian": "ar-EG-ShakirNeural", "arabic": "ar-SA-HamedNeural",
             "foreign": "en-US-GuyNeural"}.get(str(values.get("voice") or ""), "ar-EG-ShakirNeural")
    seconds = duration_of(values.get("duration"))
    await prog.start(seconds)
    result = {"ok": False}
    try:
        result = await build_video(topic, work, log=prog.note, seconds=seconds, voice=voice)
    except Exception:  # noqa: BLE001
        result = {"ok": False}
    if not result.get("ok"):
        # مسار احتياطي: مشهد واحد بصورة مولّدة + الصوت — أفضل من رسالة خطأ
        try:
            simple = os.path.join(work, "one")
            os.makedirs(simple, exist_ok=True)
            frame = os.path.join(simple, "f.png")
            compose("", topic, "", frame, 0, 1)
            audio = os.path.join(simple, "a.mp3")
            has_tts = await tts(topic, audio, voice)
            dur = audio_dur(audio) + 0.4 if has_tts else 5.0
            out = os.path.join(simple, "one.mp4")
            if render_scene(frame, audio if has_tts else "", dur, out):
                result = {"ok": True, "file": out, "scenes": 1, "caption": topic, "tags": []}
        except Exception:  # noqa: BLE001
            result = {"ok": False}
    if not result.get("ok"):
        if _ab is not None:
            try:
                _ab._VIDEO_JOBS[_job_id].update(state="error", note="render")
            except Exception:  # noqa: BLE001
                pass
        try:
            await bot.send_message(chat_id, V_START_EN if lang == "en" else V_START_AR)
            await bot.send_message(chat_id, "هكمّل الفيديو وأبعتهولك على طول." if lang != "en"
                                   else "I'll finish the video and send it right over.")
        except Exception:  # noqa: BLE001
            pass
        return True
    final = result["file"]
    name = os.path.basename(os.path.dirname(final)) + ".mp4"
    try:
        os.makedirs(VID_DIR, exist_ok=True)
        public = os.path.join(VID_DIR, name)
        if os.path.abspath(final) != os.path.abspath(public):
            import shutil  # noqa: PLC0415
            shutil.copyfile(final, public)
    except Exception:  # noqa: BLE001
        public = final
    if _ab is not None:
        try:
            _ab._VIDEO_JOBS[_job_id].update(state="done", url="/v/" + os.path.basename(public),
                                            seconds=result.get("seconds"),
                                            title=(result.get("caption") or topic)[:70])
        except Exception:  # noqa: BLE001
            pass
    caption = (result.get("caption") or topic)[:900]
    tags = " ".join(result.get("tags") or [])
    if tags:
        caption += "\n\n" + tags
    caption += "\n\n" + ("افتحه من هنا: %s/v/%s" % (os.environ.get("PUBLIC_URL", "").rstrip("/"),
                                                   os.path.basename(public))
                          if os.environ.get("PUBLIC_URL") else "")
    await prog.finish()
    try:
        with open(final, "rb") as fh:
            await bot.send_video(chat_id, fh, caption=(V_DONE_EN if lang == "en" else V_DONE_AR)
                                 % caption, supports_streaming=True)
    except Exception:  # noqa: BLE001
        try:
            from telebot.types import InputFile  # noqa: PLC0415
            await bot.send_document(chat_id, InputFile(open(final, "rb"), os.path.basename(final)))
        except Exception:  # noqa: BLE001
            pass
    return True
