"""رندر فيديو رأسي 1080×1920 برّه عملية الويب (بيتندّه من GitHub Actions).

المدخل: JSON فيه topic + style + seconds + مشاهد (نص عربي لكل مشهد) + روابط الصور.
المخرج: MP4 H.264 1080×1920 بدون علامة مائية، حركة كاميرا خفيفة، نص عربي واضح.
مفيش أي توليد هنا غير التركيب: الصور بتيجي جاهزة (السيرفر بيولّدها بمولّد الصور)،
والسكربت ده بيقص ويركّب ويكتب النص.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

W, H = 1080, 1920
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
)


def _font() -> str:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    for root, _dirs, files in os.walk("/usr/share/fonts"):
        for name in files:
            if name.lower().endswith((".ttf", ".otf")) and "arab" in name.lower():
                return os.path.join(root, name)
    return ""


def _run(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(args, capture_output=True, text=True)
    return proc.returncode, (proc.stderr or "")[-1200:]


def _download(url: str, dest: str) -> bool:
    if url and os.path.exists(url):  # مسار محلي (اختبار أو ملف على الـrunner)
        try:
            shutil.copyfile(url, dest)
            return os.path.getsize(dest) > 2000
        except Exception:  # noqa: BLE001
            return False
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "zakai-video/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        return os.path.getsize(dest) > 2000
    except Exception as exc:  # noqa: BLE001
        print("download failed:", url[:60], type(exc).__name__, str(exc)[:120])
        return False


def _scene_clip(img: str, seconds: float, out: str, zoom_in: bool) -> bool:
    """لقطة واحدة بحركة كاميرا خفيفة (Ken Burns) بمقاس 1080×1920."""
    frames = max(1, int(round(seconds * 30)))
    z = "min(zoom+0.0008,1.12)" if zoom_in else "if(lte(zoom,1.0),1.12,max(1.001,zoom-0.0008))"
    vf = (
        "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
        "zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=%d:s=%dx%d:fps=30,"
        "format=yuv420p" % (W * 2, H * 2, W, H, z, frames, W, H)
    )
    code, err = _run([
        "ffmpeg", "-y", "-loop", "1", "-i", img, "-t", "%.3f" % seconds,
        "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", out,
    ])
    if code != 0:
        print("scene clip failed:", err[-400:])
    return code == 0


def _draw_text(text: str, seconds: float, out: str, font: str) -> bool:
    """طبقة نص عربي شفافة — النص بيتبني بـPIL عشان التشكيل والاتجاه يطلعوا صح."""
    from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    size = 84 if len(text) <= 42 else (64 if len(text) <= 70 else 52)
    try:
        fnt = ImageFont.truetype(font, size) if font else ImageFont.load_default()
    except Exception:  # noqa: BLE001
        fnt = ImageFont.load_default()
    lines, current = [], ""
    for word in text.split():
        probe = (current + " " + word).strip()
        width = draw.textlength(probe, font=fnt)
        if width > W - 140 and current:
            lines.append(current)
            current = word
        else:
            current = probe
    if current:
        lines.append(current)
    total_h = len(lines) * int(size * 1.35)
    y = H - 300 - total_h
    for line in lines:
        width = draw.textlength(line, font=fnt)
        x = (W - width) / 2
        for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3)):
            draw.text((x + dx, y + dy), line, font=fnt, fill=(0, 0, 0, 190))
        draw.text((x, y), line, font=fnt, fill=(255, 255, 255, 255))
        y += int(size * 1.35)
    png = out + ".png"
    img.save(png)
    code, err = _run([
        "ffmpeg", "-y", "-loop", "1", "-i", png, "-t", "%.3f" % seconds,
        "-vf", "format=rgba,fade=in:st=0:d=0.4:alpha=1",
        "-c:v", "qtrle", "-pix_fmt", "argb", out,
    ])
    if code != 0:
        print("text layer failed:", err[-300:])
    return code == 0


def render(spec: dict) -> dict:
    topic = str(spec.get("topic") or "").strip()
    seconds = float(spec.get("seconds") or 30)
    scenes = spec.get("scenes") or []
    images = spec.get("images") or []
    out_path = spec.get("out") or os.path.join(tempfile.gettempdir(), "zakai_video.mp4")
    font = _font()
    if not images:
        return {"ok": False, "error": "no images"}

    per = max(2.5, seconds / max(1, len(images)))
    work = tempfile.mkdtemp(prefix="zakai-video-")
    clips, layers = [], []
    try:
        for idx, url in enumerate(images):
            img = os.path.join(work, "img%d.jpg" % idx)
            if not _download(url, img):
                continue
            clip = os.path.join(work, "clip%d.mp4" % idx)
            if not _scene_clip(img, per, clip, zoom_in=(idx % 2 == 0)):
                continue
            clips.append(clip)
            text = ""
            if idx < len(scenes):
                text = str((scenes[idx] or {}).get("text") or "")
            if text:
                layer = os.path.join(work, "txt%d.mov" % idx)
                if _draw_text(text, per, layer, font):
                    layers.append((idx, layer))
        if not clips:
            return {"ok": False, "error": "no clips"}

        concat_list = os.path.join(work, "list.txt")
        with open(concat_list, "w", encoding="utf-8") as fh:
            for clip in clips:
                fh.write("file '%s'\n" % clip)
        silent = os.path.join(work, "silent.mp4")
        code, err = _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
                          "-c", "copy", silent])
        if code != 0:
            return {"ok": False, "error": "concat failed: " + err[-300:]}

        if layers:
            inputs = ["-i", silent]
            for _idx, layer in layers:
                inputs += ["-i", layer]
            filters = []
            last = "0:v"
            for pos, (idx, _layer) in enumerate(layers, start=1):
                start = idx * per
                filters.append(
                    "[%d:v]format=rgba,setpts=PTS-STARTPTS+%.3f/TB[t%d]" % (pos, start, pos))
                filters.append("[%s][t%d]overlay=0:0:enable='between(t,%.3f,%.3f)'[v%d]"
                               % (last, pos, start, start + per, pos))
                last = "v%d" % pos
            args = (["ffmpeg", "-y"] + inputs +
                    ["-filter_complex", ";".join(filters), "-map", "[%s]" % last,
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path])
            code, err = _run(args)
            if code != 0:
                print("overlay failed:", err[-400:])
                shutil.copyfile(silent, out_path)
        else:
            shutil.copyfile(silent, out_path)
        size = os.path.getsize(out_path) if os.path.exists(out_path) else 0
        return {"ok": size > 50000, "path": out_path, "bytes": size,
                "scenes": len(clips), "seconds": round(per * len(clips), 1),
                "font": os.path.basename(font) if font else ""}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    raw = sys.argv[1] if len(sys.argv) > 1 else ""
    if raw and os.path.exists(raw):
        with open(raw, encoding="utf-8") as fh:
            spec = json.load(fh)
    else:
        spec = json.loads(raw or "{}")
    result = render(spec)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
