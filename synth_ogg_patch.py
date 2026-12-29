"""يجعل /synth على سيرفر Colab يرجّع OGG مضغوط بدل WAV خام.

الـJSON contract زي ما هو (audio_b64)، فالبوت القديم بيشتغل من غير أي deploy،
بس الحجم بينزل من ~400KB لـ ~40KB.

يتنفّذ جوه Colab بعد ما app و synth يكونوا متعرّفين:
    exec(urllib.request.urlopen(RAW_URL).read().decode())
"""
import io
import shutil
import subprocess
import time
import base64

from fastapi import Request
from fastapi.responses import JSONResponse
import soundfile as sf


def _encode_ogg(audio):
    """يرجّع (bytes, fmt). Opus لو ffmpeg موجود، وإلا Vorbis."""
    buf = io.BytesIO()
    sf.write(buf, audio, 24000, format="WAV")
    if shutil.which("ffmpeg"):
        try:
            open("/tmp/_synth_in.wav", "wb").write(buf.getvalue())
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", "/tmp/_synth_in.wav",
                 "-c:a", "libopus", "-b:a", "32k", "-ar", "48000", "/tmp/_synth_out.ogg"],
                check=True,
            )
            return open("/tmp/_synth_out.ogg", "rb").read(), "ogg/opus"
        except Exception:  # noqa: BLE001
            pass
    out = io.BytesIO()
    sf.write(out, audio, 24000, format="OGG", subtype="VORBIS")
    return out.getvalue(), "ogg/vorbis"


async def _synth_compact(request: Request):
    data = await request.json()
    t0 = time.time()
    audio = synth(
        data.get("text", ""),
        data.get("voice", "female"),
        int(data.get("num_step", 8)),
    )
    blob, fmt = _encode_ogg(audio)
    return JSONResponse({
        "ok": True,
        "ms": int((time.time() - t0) * 1000),
        "fmt": fmt,
        "audio_b64": base64.b64encode(blob).decode(),
    })


app.router.routes = [r for r in app.router.routes if getattr(r, "path", "") != "/synth"]
app.add_api_route("/synth", _synth_compact, methods=["POST"])
print("SYNTH COMPACT OK")
