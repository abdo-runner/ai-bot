"""تركيب فيديو من كليبات متحركة: تنزيل + concat من غير إعادة ترميز."""
import json
import os
import subprocess
import urllib.request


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


def build(clips, out_path: str = "/tmp/zakai_video.mp4"):
    os.makedirs("/tmp/clips", exist_ok=True)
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
        paths.append((p, info))
    if not paths:
        return None
    first = paths[0][1]
    key = (first.get("codec_name"), first.get("width"), first.get("height"))
    for p, info in paths[1:]:
        if (info.get("codec_name"), info.get("width"), info.get("height")) != key:
            _log("clip mismatch:", p, info)
            return None
    lst = "/tmp/clips/list.txt"
    with open(lst, "w") as fh:
        for p, _ in paths:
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
         len(paths), "clips")
    return out_path
