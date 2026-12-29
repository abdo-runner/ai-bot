"""رندر فيديو القصة على الـrunner: wav جاهز + صورة لكل جملة + زوم بطيء."""
import json, os, subprocess, sys, time, urllib.parse, urllib.request

APP = os.environ.get("APP_URL", "").rstrip("/")
KEY = os.environ.get("APP_KEY", "").strip()
JOB = os.environ.get("STORY_JOB", "").strip()
WORK = "/tmp/story"
W, H, FPS = 1080, 1920, 30
STARTED = time.time()


def log(*a):
    print("[%5.1fs]" % (time.time() - STARTED), *a, flush=True)


def fetch(url, path):
    with urllib.request.urlopen(url, timeout=180) as r, open(path, "wb") as fh:
        fh.write(r.read())
    return path


def main():
    if not APP or not KEY or not JOB:
        log("APP_URL/APP_KEY/STORY_JOB مش مضبوطين")
        return 1
    os.makedirs(WORK, exist_ok=True)
    man = json.loads(urllib.request.urlopen(
        f"{APP}/api/story/manifest?key={urllib.parse.quote(KEY)}&id={JOB}", timeout=60).read())
    log("manifest:", man.get("dur"), "s,", len(man.get("sentences", [])), "sentences,",
        len(man.get("images", [])), "images")
    wav = fetch(man["wav"], os.path.join(WORK, "voice.wav"))
    imgs = [fetch(u, os.path.join(WORK, f"img{i:02d}.png")) for i, u in enumerate(man["images"])]
    sents = man["sentences"]
    n = min(len(sents), len(imgs))
    if n < 3:
        log("مش كفاية مشاهد:", n)
        return 1
    segs = []
    for i in range(n):
        a = float(sents[i]["start"])
        b = float(sents[i]["end"])
        d = max(0.6, b - a)
        out = os.path.join(WORK, f"seg{i:02d}.mp4")
        frames = int(round(d * FPS)) + 1
        z = ("zoompan=z='min(1.0+0.0009*on,1.12)'" if i % 2 == 0
             else "zoompan=z='max(1.12-0.0009*on,1.0)'")
        vf = (f"scale={int(W*1.35)}:{int(H*1.35)}:force_original_aspect_ratio=increase,"
              f"crop={int(W*1.35)}:{int(H*1.35)},"
              f"{z}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
              f"format=yuv420p")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", imgs[i], "-t", f"{d:.3f}",
                        "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                        "-r", str(FPS), out], check=True)
        segs.append(out)
        log("scene", i + 1, "of", n, "done")
    lst = os.path.join(WORK, "list.txt")
    open(lst, "w").write("".join(f"file '{s}'\n" for s in segs))
    final = os.path.join(WORK, "final.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-i", wav, "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart",
                    final], check=True)
    log("video:", round(os.path.getsize(final) / 1048576, 2), "MB")
    boundary = "----zakai"
    body = bytearray()
    for k, v in {"id": JOB, "status": "done", "caption": "", "report":
                 json.dumps({"seconds": round(time.time() - STARTED, 1), "sentences": n})}.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"video\"; "
             f"filename=\"zakai.mp4\"\r\nContent-Type: video/mp4\r\n\r\n").encode()
    body += open(final, "rb").read() + b"\r\n" + (f"--{boundary}--\r\n").encode()
    req = urllib.request.Request(f"{APP}/api/render/result?key={urllib.parse.quote(KEY)}",
                                 data=bytes(body),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        log("result:", r.read().decode()[:200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
