"""صوت الفيلم في نداء واحد + تقسيمه لمقاطع على الصمت."""
import os
import re
import subprocess


def _ffmpeg() -> str:
    return os.environ.get("FFMPEG_BIN", "ffmpeg")


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def media_dur(path: str) -> float:
    out = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=nw=1:nk=1", path]).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def silence_mids(path: str, noise: str = "-32dB", hold: str = "0.09"):
    out = _run([_ffmpeg(), "-v", "info", "-i", path,
                "-af", f"silencedetect=noise={noise}:d={hold}", "-f", "null", "-"]).stderr
    starts = [float(m.group(1)) for m in re.finditer(r"silence_start: ([0-9.]+)", out)]
    ends = [float(m.group(1)) for m in re.finditer(r"silence_end: ([0-9.]+)", out)]
    return [(a + b) / 2 for a, b in zip(starts, ends)]


def split_by_silence(src: str, lines, work: str, gap: float = 0.25):
    """يقسّم mp3 واحد لـ v0..vN.mp3 بحسب الصمت، ويرجّع مدة كل مقطع."""
    total = media_dur(src)
    if total <= 0:
        raise RuntimeError("ملف الصوت فاضي: " + src)
    mids = silence_mids(src)
    weights = [max(3, len(l)) for l in lines]
    acc, bounds = 0.0, [0.0]
    for w in weights[:-1]:
        acc += w
        bounds.append(total * acc / sum(weights))
    bounds.append(total)
    snapped = [0.0]
    for i in range(1, len(lines)):
        t = bounds[i]
        cands = [m for m in mids if abs(m - t) < 0.9 and m > snapped[-1] + gap]
        snapped.append(min(cands, key=lambda m: abs(m - t)) if cands else t)
    snapped.append(total)
    durs = []
    for i in range(len(lines)):
        a, b = snapped[i], snapped[i + 1]
        dst = os.path.join(work, "v%d.mp3" % i)
        _run([_ffmpeg(), "-v", "error", "-y", "-ss", "%.3f" % a, "-to", "%.3f" % b,
              "-i", src, "-c:a", "libmp3lame", "-q:a", "4", dst])
        durs.append(round(media_dur(dst), 3))
    return durs
