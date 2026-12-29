"""فيديو القصة: سكربت حكائي + صوت واحد متصل + صورة مولّدة لكل جملة.

الستاندرد المعتمد من عبدو (٢٩/١٢): صوت Gemini/Algenib، صور كرتونية بنفس الستايل
والشخصية، زوم بطيء، وكل صورة لازم تطابق جملتها.
"""
from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import urllib.error
import urllib.request

import voice

STYLE = ("Egyptian storybook illustration, hand-drawn digital painting, warm muted earth palette "
         "(ochre, olive, dusty blue), soft diffused light, gentle grain, simple stylized characters "
         "with minimal facial detail, no text, no lettering, vertical 9:16 composition, cinematic "
         "and emotional, children's-book quality")

CHAR = ("a humble Egyptian man in his fifties, short grey beard, simple worn grey galabeya, "
        "kind tired eyes")

IMAGE_MODELS = ("gemini-2.5-flash-image", "gemini-2.0-flash-preview-image-generation")
SCRIPT_MODELS = ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite",
                 "gemini-3-flash-preview", "gemini-3.1-flash-lite")

SCRIPT_RULES = """اكتب سكربت فيديو قصير (حوالي ٩٠ ثانية كلام) عن الموضوع ده، بلهجة مصرية عامية طبيعية.
الشروط:
- حكاية ليها بداية وحدث وتحول وخلاصة، مش جُمل متراصة.
- كل جملة من ٨ لـ١٤ كلمة، وبينها روابط طبيعية (وبعدين، وفي يوم، ولما، فـ).
- ممنوع أي خطأ إملائي أو نحوي. اكتب «ربنا» مش «ربا»، و«ملأ» مش «ملى»، والهمزات صح.
- ممنوع مقدمات أو عناوين أو إيموجي أو هاشتاجات. الكلام بس.
- كل جملة في سطر لوحدها، وفي الآخر سطر خلاصة قصير.
الموضوع: """


def _key() -> str:
    return (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()


def _post(url: str, payload: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def make_script(topic: str) -> str:
    key = _key()
    if not key:
        raise RuntimeError("no_key")
    last = ""
    for model in SCRIPT_MODELS:
        try:
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
                   f":generateContent?key={key}")
            data = _post(url, {"contents": [{"parts": [{"text": SCRIPT_RULES + topic}]}]}, 90)
            parts = data["candidates"][0]["content"]["parts"]
            text = " ".join(p.get("text", "") for p in parts if p.get("text")).strip()
            text = re.sub(r"[\u200f\u200e]", "", text)
            if len(text.split()) >= 40:
                return text
            last = f"too short from {model}"
        except Exception as exc:  # noqa: BLE001
            body = ""
            try:
                body = exc.read().decode()[:160]  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            last = f"{model}: {type(exc).__name__}: {body}"
    raise RuntimeError("script failed: " + last)


def _pollinations(prompt: str, path: str, seed: int) -> bool:
    import urllib.parse as up
    url = ("https://image.pollinations.ai/prompt/" + up.quote(prompt[:380])
           + f"?width=1080&height=1920&nologo=true&model=flux&seed={seed}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 zakai"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read()
        if len(data) > 20000 and (data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")):
            open(path, "wb").write(data)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def make_image(scene: str, path: str, seed: int = 7) -> str:
    """صورة واحدة للجملة. Gemini الأول، وبعده Pollinations."""
    prompt = f"{STYLE}. Character (keep identical in every image): {CHAR}. Scene: {scene}."
    key = _key()
    if key:
        for model in IMAGE_MODELS:
            try:
                url = (f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
                       f":generateContent?key={key}")
                data = _post(url, {"contents": [{"parts": [{"text": prompt}]}],
                                   "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}}, 150)
                for part in data["candidates"][0]["content"]["parts"]:
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        open(path, "wb").write(base64.b64decode(inline["data"]))
                        return model
            except Exception:  # noqa: BLE001
                continue
    if _pollinations(prompt, path, seed):
        return "pollinations"
    raise RuntimeError("image failed")


def scene_prompts(sentences: list[str]) -> list[str]:
    """يحوّل كل جملة لوصف مشهد بصري (بدون نص في الصورة)."""
    key = _key()
    if not key:
        return [s[:180] for s in sentences]
    prompt = ("حوّل كل جملة لوصف مشهد بصري واحد بالإنجليزي لصورة كرتونية. "
              "الوصف يوصف اللي بيتقال بالحرف (مين، فين، بيعمل إيه)، من غير أي نص أو كلام في الصورة، "
              "ومن غير تجسيد للذات الإلهية أو شخصيات دينية. "
              "رجّع سطر واحد لكل جملة بنفس الترتيب، من غير ترقيم ولا شرح.\n\n"
              + "\n".join(f"{i+1}. {s}" for i, s in enumerate(sentences)))
    for model in SCRIPT_MODELS:
        try:
            url = (f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
                   f":generateContent?key={key}")
            data = _post(url, {"contents": [{"parts": [{"text": prompt}]}]}, 90)
            text = " ".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()
            lines = [re.sub(r"^\s*\d+[\.\)-]\s*", "", ln).strip() for ln in text.splitlines() if ln.strip()]
            if len(lines) == len(sentences):
                return lines
        except Exception:  # noqa: BLE001
            continue
    return [s[:180] for s in sentences]


REGISTRY: dict = {}
STATUS: dict = {}


def build(topic: str, workdir: str | None = None) -> dict:
    """يعمل السكربت + الصوت + صورة لكل جملة، ويرجّع كل حاجة جاهزة للـrunner."""
    script = make_script(topic)
    info = voice.synthesize(script, workdir=workdir)
    sentences = [s["text"] for s in info["sentences"]]
    scenes = scene_prompts(sentences)
    workdir = os.path.dirname(info["wav_path"])
    images = []
    for i, scene in enumerate(scenes):
        path = os.path.join(workdir, f"scene{i:02d}.png")
        make_image(scene, path, seed=100 + i)
        images.append(path)
    out = {"topic": topic, "script": script, "wav_path": info["wav_path"],
           "dur": info["dur"], "sentences": info["sentences"], "images": images}
    return out
