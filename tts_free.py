"""صوت مجاني دائم — edge-tts (أصوات مايكروسوفت، بدون أي مفتاح ولا كوتة يومية عملية).

الترتيب: edge-tts الأول، ولو وقع نرجع لـgemini_tts، ولو وقع برضه نرجّع None
عشان المستدعي يجرب أي محرك تاني عنده.
"""
from __future__ import annotations

import asyncio
import os
import tempfile

DEFAULT_VOICE = os.environ.get("EDGE_TTS_VOICE", "ar-EG-SalmaNeural")
FALLBACK_VOICES = ("ar-EG-SalmaNeural", "ar-SA-ZariyahNeural", "ar-AE-FatimaNeural")


def _run(text: str, voice: str) -> bytes:
    import edge_tts  # noqa: PLC0415

    path = tempfile.mktemp(suffix=".mp3")
    try:
        asyncio.run(edge_tts.Communicate(text, voice).save(path))
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def say(text: str, voice: str | None = None) -> bytes:
    """نص -> mp3 bytes جاهز لتيليجرام. بيرجّع b"" لو فشل كله."""
    text = (text or "").strip()
    if not text:
        return b""
    voices = [voice or DEFAULT_VOICE] + [v for v in FALLBACK_VOICES if v != (voice or DEFAULT_VOICE)]
    for name in voices:
        try:
            data = _run(text, name)
            if data:
                return data
        except Exception:  # noqa: BLE001
            continue
    return b""


def say_async(text: str, voice: str | None = None) -> bytes:
    """نفس الحاجة لو المستدعي async — بينفّذ في thread عشان الحلقة ماتتعطلش."""
    import concurrent.futures as _cf

    with _cf.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(say, text, voice).result(timeout=90)
