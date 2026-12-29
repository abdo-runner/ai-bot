"""صوت زكاي: نداء Gemini TTS واحد متصل للنص كله + توقيتات الجمل من الوقفات الحقيقية.

الستاندرد المعتمد (عبدو): صوت Algenib، تعليمات حكي مصري هادي، إيقاع بطيء متصل.
الكوتة المجانية بس — أي 429 أو خطأ كوتة يرجّع سبب واضح من غير ما يفضح أي مفتاح.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave

MODEL = "gemini-2.5-flash-preview-tts"
VOICE = "Algenib"
STYLE = ("لهجة مصرية عامية طبيعية، حكي قصصي هادي ومؤثر، صوت راجل دافي وحنين "
         "مش إلقاء رسمي ولا فصحى. إيقاع بطيء ومتصل، وقفة قصيرة عند النقط، "
         "ووقفة أطول عند آخر كل مقطع. مش سريع، ومش متقطع.")


def _key() -> str:
    return (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()


def _call(text: str, voice: str = VOICE, style: str = STYLE) -> tuple[bytes, int]:
    key = _key()
    if not key:
        raise RuntimeError("no_key")
    body = {
        "contents": [{"parts": [{"text": style + "\n\n" + text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={key}",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"http_{exc.code}: {detail}") from None
    part = data["candidates"][0]["content"]["parts"][0]
    inline = part["inlineData"]
    pcm = base64.b64decode(inline["data"])
    rate = 24000
    m = re.search(r"rate=(\d+)", inline.get("mimeType", ""))
    if m:
        rate = int(m.group(1))
    return pcm, rate


def _wav_bytes(pcm: bytes, rate: int) -> bytes:
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _silence_mids(path: str, dur: float) -> list[float]:
    try:
        out = subprocess.run(["ffmpeg", "-v", "info", "-i", path, "-af",
                              "silencedetect=noise=-33dB:d=0.08", "-f", "null", "-"],
                             capture_output=True, text=True).stderr
    except Exception:  # noqa: BLE001
        return []
    starts = [float(m.group(1)) for m in re.finditer(r"silence_start: ([0-9.]+)", out)]
    ends = [float(m.group(1)) for m in re.finditer(r"silence_end: ([0-9.]+)", out)]
    return [(s + e) / 2 for s, e in zip(starts, ends) if 0.4 < (s + e) / 2 < dur - 0.25]


def timings(text: str, wav_path: str, dur: float) -> dict:
    """نسبة طول الجملة + تثبيت كل حد على أقرب وقفة حقيقية."""
    sents = [s.strip() for s in re.split(r"(?<=[.!؟])\s+", text) if s.strip()]
    if not sents:
        return {"sentences": [], "method": "none"}
    mids = _silence_mids(wav_path, dur)
    chars = [len(s) for s in sents]
    total = sum(chars) or 1
    bounds = [0.0]
    acc = 0.0
    for c in chars[:-1]:
        acc += c
        bounds.append(dur * acc / total)
    bounds.append(dur)
    snapped = [0.0]
    for i in range(1, len(sents)):
        target = bounds[i]
        cands = [m for m in mids if abs(m - target) <= 1.6 and m > snapped[-1] + 0.5]
        snapped.append(min(cands, key=lambda m: abs(m - target)) if cands else target)
    snapped.append(dur)
    rows = []
    for i, s in enumerate(sents):
        rows.append({"i": i + 1, "start": round(snapped[i], 2), "end": round(snapped[i + 1], 2),
                     "secs": round(snapped[i + 1] - snapped[i], 2), "text": s})
    return {"sentences": rows, "method": "proportional+snap"}


def synthesize(text: str, voice: str = VOICE, workdir: str | None = None) -> dict:
    """يرجّع {wav_path, dur, sentences, voice} — نداء واحد للنص كله."""
    text = (text or "").strip()
    if not text:
        raise RuntimeError("empty_text")
    pcm, rate = _call(text, voice)
    workdir = workdir or tempfile.mkdtemp(prefix="zakai-voice-")
    os.makedirs(workdir, exist_ok=True)
    wav_path = os.path.join(workdir, "voice.wav")
    with open(wav_path, "wb") as fh:
        fh.write(_wav_bytes(pcm, rate))
    dur = round(len(pcm) / 2.0 / rate, 2)
    info = timings(text, wav_path, dur)
    return {"wav_path": wav_path, "dur": dur, "voice": voice, "rate": rate,
            "sentences": info.get("sentences", []), "method": info.get("method"),
            "words_per_min": round(len(text.split()) / max(dur, 1) * 60)}


# جوبات الصوت الجاهزة (job_id -> info) — البوت بيحفظها والـrunner بينزّلها
REGISTRY: dict = {}
