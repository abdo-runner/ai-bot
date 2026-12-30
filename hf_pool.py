"""Free image-to-video pool on Hugging Face Spaces (ZeroGPU).

Measured on 29/12/2026 with a free HF account:
  * free account quota = 5 minutes of GPU per day
  * each Space call reserves 120s of that quota (the Space's own @spaces.GPU duration)
  => 2 calls per account per day.  A third call fails with
     "You have exceeded your free ZeroGPU quota (120s requested vs -8s left)".

So the pool is deliberately small: one account, two clips, then it stops until
the daily reset.  Nothing here tries to get around that.

Every clip is logged to quota.json so a job fails fast instead of burning a
call on a Space that will reject it.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import time
from datetime import date, datetime

# Deployment-safe paths: env wins, otherwise keep the state next to this file so
# a server deploy does not lose the daily counter on every restart.
_HERE = os.path.dirname(os.path.abspath(__file__))
HF_TOKEN_PATH = os.environ.get("HF_TOKEN_PATH") or os.path.join(_HERE, ".hf_token")
QUOTA_PATH = os.environ.get("VIDEO_QUOTA_PATH") or os.path.join(_HERE, "quota.json")
DAILY_CALLS = 2          # measured: 300s / 120s
VISION_URL = os.environ.get("VISION_URL", "")
SETUP_KEY = os.environ.get("SETUP_KEY", "")

# Spaces that answered a real i2v call. Add more as they are verified; the
# caller picks the first one that is RUNNING and not rate-limited.
SPACES = [
    {
        "id": "prithivMLmods/Wan2.2-Fast",
        "api": "/generate_video",
        "kind": "wan_b64",
        "max_seconds": 5.0,
        "note": "480x832, 4 steps, ~15s wall for a 2s clip",
    },
    {
        "id": "Lightricks/ltx-video-distilled",
        "api": None,  # needs its endpoint mapped before use
        "kind": "unknown",
        "max_seconds": 5.0,
        "note": "faster distilled model, endpoint not mapped yet",
    },
]

STYLE_PREFIX = {
    "realistic": "cinematic photoreal footage, natural light, shallow depth of field, ",
    "cartoon": "hand-drawn animation style, bold outlines, flat colors, ",
    "text_on_image": "cinematic still with clean typography space, ",
}


def token() -> str:
    """Env first (what a host sets), then a file next to the module."""
    env = os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN")
    if env:
        return env.strip()
    return open(HF_TOKEN_PATH).read().strip()


def _today() -> str:
    return date.today().isoformat()


def ledger() -> dict:
    if os.path.exists(QUOTA_PATH):
        try:
            return json.load(open(QUOTA_PATH))
        except Exception:
            pass
    return {}


def calls_left() -> int:
    used = ledger().get(_today(), {}).get("calls", 0)
    return max(0, DAILY_CALLS - used)


def _record_call(space_id: str, seconds: float) -> None:
    data = ledger()
    day = data.setdefault(_today(), {"calls": 0, "clips": []})
    day["calls"] += 1
    day["clips"].append({"space": space_id, "seconds": seconds, "at": datetime.now().isoformat(timespec="seconds")})
    json.dump(data, open(QUOTA_PATH, "w"), indent=1)


def last_frame(video_path: str, out_png: str) -> str:
    """Grab the final frame so the next clip can start from it (no cut)."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-sseof", "-0.15", "-i", video_path,
         "-frames:v", "1", "-update", "1", out_png],
        check=True, capture_output=True,
    )
    return out_png


def _b64(path: str) -> str:
    with open(path, "rb") as fh:
        return "data:image/jpeg;base64," + base64.b64encode(fh.read()).decode()


def generate(
    image_path: str,
    prompt: str,
    seconds: float = 5.0,
    style: str = "realistic",
    seed: int = 42,
    space_id: str | None = None,
) -> dict:
    """One i2v call. Returns {video, seconds, wall, space}."""
    if calls_left() <= 0:
        raise RuntimeError("daily free quota used (2 calls); resets at ~16:36 local")
    from gradio_client import Client

    space = next((s for s in SPACES if s["id"] == space_id), None) or SPACES[0]
    if space["kind"] != "wan_b64":
        raise RuntimeError(f"space {space['id']} has no mapped endpoint yet")

    seconds = min(float(seconds), space["max_seconds"])
    full_prompt = STYLE_PREFIX.get(style, "") + prompt
    client = Client(space["id"], token=token(), verbose=False)
    t0 = time.time()
    result = client.predict(
        image_b64=_b64(image_path),
        prompt=full_prompt,
        steps=4,
        negative_prompt="blurry, static, frozen, low quality, text, watermark",
        duration_seconds=seconds,
        guidance_scale=1.0,
        guidance_scale_2=1.0,
        seed=seed,
        randomize_seed=False,
        api_name=space["api"],
    )
    wall = round(time.time() - t0, 1)
    payload = result["video"] if isinstance(result, dict) else result
    if not isinstance(payload, str) or not payload.startswith("data:video"):
        raise RuntimeError(f"unexpected Space output: {str(payload)[:120]}")
    raw = base64.b64decode(payload.split(",", 1)[1])
    out = tempfile.mktemp(suffix=".mp4", dir=tempfile.gettempdir())
    with open(out, "wb") as fh:
        fh.write(raw)
    _record_call(space["id"], seconds)
    return {"video": out, "seconds": seconds, "wall": wall, "space": space["id"]}


def vision_check(frame_path: str, sentence: str, timeout: int = 60) -> dict:
    """Ask the bot's /api/vision whether a frame matches the sentence.

    Note from measurement: baked-in text on the frame makes the model answer
    match=false, so pass a frame cropped above any caption.
    """
    import urllib.request

    body = json.dumps({"image_b64": _b64(frame_path).split(",", 1)[1], "sentence": sentence}).encode()
    req = urllib.request.Request(
        f"{VISION_URL}?key={SETUP_KEY}", data=body,
        headers={"Content-Type": "application/json"},
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    data["wall"] = round(time.time() - t0, 2)
    return data


if __name__ == "__main__":
    print("calls left today:", calls_left())
    print("ledger:", json.dumps(ledger(), indent=1)[:400])
