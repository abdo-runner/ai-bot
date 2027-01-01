"""تركيب فيديو من كليبات متحركة: تنزيل + قص العلامة + توحيد + نص عربي + concat."""
import glob
import json
import os
import subprocess
import urllib.request

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabicUI-Regular.ttf",
)


def _log(*parts):
    print(*parts, flush=True)


def _download(url: str, path: str) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "zakai-video/1.0"})
    with urllib.request.urlopen(req, timeout=300) as resp, open(path, "wb") as fh:
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            fh.write(chunk)
    return os.path.getsize(path)


def _probe(path: str):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height", "-of", "json", path],
        capture_output=True, text=True)
    try:
        return json.loads(out.stdout)["streams"][0]
    except Exception:
        return None


def _duration(path: str) -> str:
    return subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
        capture_output=True, text=True).stdout.strip()


def _even(v: float) -> int:
    v = int(round(v))
    return v - (v % 2)


def _font_path():
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    hits = glob.glob("/usr/share/fonts/**/*rabic*.ttf", recursive=True)
    return hits[0] if hits else ""


def _caption_png(text: str, width: int, out_path: str) -> bool:
    """صورة شفافة فيها النص العربي جاهز للحرق على الفيديو."""
    text = (text or "").strip()
    if not text:
        return False
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415
        import arabic_reshaper  # noqa: PLC0415
        from bidi.algorithm import get_display  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        _log("caption deps missing:", type(exc).__name__)
        return False
    font_file = _font_path()
    if not font_file:
        _log("caption font missing")
        return False
    shaped = get_display(arabic_reshaper.reshape(text))
    size = max(28, int(width * 0.055))
    font = ImageFont.truetype(font_file, size)
    img = Image.new("RGBA", (width, int(size * 2.4)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    box = draw.textbbox((0, 0), shaped, font=font)
    w = box[2] - box[0]
    h = box[3] - box[1]
    x = (width - w) // 2
    y = (img.height - h) // 2 - box[1]
    pad = int(size * 0.45)
    draw.rectangle([x - pad, y + box[1] - pad // 2, x + w + pad, y + box[1] + h + pad // 2],
                   fill=(0, 0, 0, 150))
    draw.text((x, y), shaped, font=font, fill=(255, 255, 255, 255))
    img.save(out_path, "PNG")
    return True


def build(clips, out_path: str = "/tmp/zakai_video.mp4", crop_pct: float = 0.0,
          captions=None):
    """ينزّل الكليبات، يقص شريط العلامة، يوحّد المقاس، يحط النص العربي، ويركّبهم."""
    os.makedirs("/tmp/clips", exist_ok=True)
    captions = list(captions or [])
    paths = []
    for i, url in enumerate(clips):
        p = "/tmp/clips/c%d.mp4" % i
        try:
            size = _download(url, p)
        except Exception as exc:  # noqa: BLE001
            _log("clip %d download failed:" % (i + 1), type(exc).__name__, str(exc)[:120])
            return None
        info = _probe(p)
        if not info:
            _log("clip %d is not a video:" % (i + 1), size, "bytes")
            return None
        _log("clip %d:" % (i + 1), size, "bytes", info.get("codec_name"),
             info.get("width"), "x", info.get("height"), _duration(p), "s")
        paths.append(p)
    if not paths:
        return None

    base = _probe(paths[0]) or {}
    w = int(base.get("width") or 0)
    h = int(base.get("height") or 0)
    if not w or not h:
        _log("first clip has no video stream")
        return None
    cut = int(h * max(0.0, min(0.25, float(crop_pct or 0.0))))
    tw, th = _even(w), _even(h - cut)
    _log("target:", tw, "x", th, "crop_bottom:", cut, "px")

    norm = []
    for i, p in enumerate(paths):
        n = "/tmp/clips/n%d.mp4" % i
        cap = captions[i] if i < len(captions) else ""
        cap_png = "/tmp/clips/cap%d.png" % i
        has_cap = bool(cap) and _caption_png(cap, tw, cap_png)
        if has_cap:
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", p, "-i", cap_png,
                   "-filter_complex",
                   "[0:v]crop=%d:%d:0:0,scale=%d:%d[bg];[bg][1:v]overlay=(W-w)/2:H-h-%d"
                   % (tw, th, tw, th, int(th * 0.07)),
                   "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                   "-pix_fmt", "yuv420p", "-r", "30", n]
        else:
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", p,
                   "-vf", "crop=%d:%d:0:0,scale=%d:%d" % (tw, th, tw, th),
                   "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                   "-pix_fmt", "yuv420p", "-r", "30", n]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            _log("normalize failed clip %d:" % (i + 1), (res.stderr or "")[:200])
            return None
        info = _probe(n)
        if not info or int(info.get("width") or 0) != tw or int(info.get("height") or 0) != th:
            _log("normalize mismatch clip %d:" % (i + 1), info)
            return None
        norm.append(n)
    _log("captions burned:", sum(1 for i in range(len(norm)) if i < len(captions) and captions[i]))

    lst = "/tmp/clips/list.txt"
    with open(lst, "w") as fh:
        for p in norm:
            fh.write("file '%s'\n" % p)
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
         "-c", "copy", "-movflags", "+faststart", out_path],
        capture_output=True, text=True)
    if res.returncode != 0:
        _log("concat failed:", (res.stderr or "")[:200])
        return None
    if not os.path.exists(out_path) or os.path.getsize(out_path) < 50000:
        _log("concat output too small")
        return None
    _log("concat ok:", os.path.getsize(out_path), "bytes", _duration(out_path), "s",
         len(norm), "clips", tw, "x", th)
    return out_path
