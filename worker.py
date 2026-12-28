"""ZakAI render worker — runs the cinematic pipeline off the bot host.

Deployed as a Docker service (Hugging Face Space / any container host with >=2 GB RAM).
The bot posts a script, this renders, and the bot downloads the finished mp4.

Endpoints (all require ?key=WORKER_KEY):
  GET  /healthz                     -> {"ok": true}
  POST /job    {"topic","script"}   -> {"id": "..."}
  GET  /status?id=...               -> {"status","steps","error","gate"}
  GET  /file?id=...                 -> mp4 bytes
"""
import json
import os
import secrets
import threading
import time

from flask import Flask, abort, jsonify, request, send_file

import cine

app = Flask(__name__)
WORKER_KEY = os.environ.get("WORKER_KEY", "").strip()
WORK = os.environ.get("WORKER_WORKDIR", "/data/jobs")
JOBS: dict = {}
LOCK = threading.Lock()
QUEUE: list = []
JOB_LIMIT = int(os.environ.get("WORKER_JOB_LIMIT", "900"))

os.makedirs(WORK, exist_ok=True)


def _auth():
    if not WORKER_KEY or request.args.get("key") != WORKER_KEY:
        abort(403)


def _voice_gemini(text, path):
    """صوت Gemini TTS (سريع وثابت) -> mp3."""
    import base64
    import subprocess
    import urllib.request

    key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not key:
        return False
    for voice in ("Orus", "Kore"):
        try:
            payload = {"contents": [{"parts": [{"text": text}]}],
                       "generationConfig": {"responseModalities": ["AUDIO"],
                                            "speechConfig": {"voiceConfig": {
                                                "prebuiltVoiceConfig": {"voiceName": voice}}}}}
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models/"
                "gemini-2.5-flash-preview-tts:generateContent?key=" + key,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode())
            pcm = b""
            for part in data["candidates"][0]["content"]["parts"]:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    pcm = base64.b64decode(inline["data"])
                    break
            if len(pcm) < 2000:
                continue
            raw = path + ".pcm"
            with open(raw, "wb") as fh:
                fh.write(pcm)
            run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "s16le",
                             "-ar", "24000", "-ac", "1", "-i", raw,
                             "-c:a", "libmp3lame", "-b:a", "128k", path])
            os.remove(raw)
            if run.returncode == 0 and os.path.getsize(path) > 2000:
                return True
        except Exception as exc:  # noqa: BLE001
            print(f"gemini tts {voice} failed: {type(exc).__name__}: {exc}", flush=True)
    return False


def _render(job_id, topic, script):
    job = JOBS[job_id]
    work = os.path.join(WORK, job_id)
    os.makedirs(work, exist_ok=True)
    started = time.time()
    try:
        catalog = cine.load_catalog()
        lines = cine.split_script(script)
        job["steps"] = "voice"
        durations = []
        for i, line in enumerate(lines):
            mp3 = os.path.join(work, "v%d.mp3" % i)
            if not _voice_gemini(line, mp3):
                raise RuntimeError("الصوت فشل على السطر %d" % (i + 1))
            durations.append(cine.media_dur(mp3))
        job["steps"] = "render"
        video, scenes = cine.build(script, topic, catalog, work, voice_lines=durations)
        audio = os.path.join(work, "voice.m4a")
        parts = []
        for s in scenes:
            wav = os.path.join(work, "a%d.wav" % s["i"])
            cine.fit_audio(os.path.join(work, "v%d.mp3" % s["i"]), s["dur"], wav)
            parts.append(wav)
        alist = os.path.join(work, "alist.txt")
        with open(alist, "w") as fh:
            for item in parts:
                fh.write("file '%s'\n" % item)
        run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "concat", "-safe", "0",
                         "-i", alist, "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000",
                         "-ac", "2", audio])
        if run.returncode != 0:
            raise RuntimeError("تجهيز الصوت فشل")
        mp4 = os.path.join(work, "final.mp4")
        cine.mux(video, audio, mp4)
        ok, problems, metrics = cine.verify(mp4, scenes, work)
        job["gate"] = {"ok": ok, "problems": problems, "scenes": metrics}
        if not ok:
            raise RuntimeError("الجودة: " + "; ".join(problems[:3]))
        job["file"] = mp4
        job["mb"] = round(os.path.getsize(mp4) / 1048576, 2)
        job["seconds"] = round(time.time() - started, 1)
        job["status"] = "done"
    except Exception as exc:  # noqa: BLE001
        job["status"] = "error"
        job["error"] = f"{type(exc).__name__}: {exc}"


def _loop():
    while True:
        with LOCK:
            item = QUEUE.pop(0) if QUEUE else None
        if not item:
            time.sleep(1)
            continue
        _render(*item)


threading.Thread(target=_loop, daemon=True).start()


@app.get("/healthz")
def healthz():
    return jsonify(ok=True, queued=len(QUEUE), jobs=len(JOBS))


@app.post("/job")
def new_job():
    _auth()
    body = request.get_json(force=True, silent=True) or {}
    topic = (body.get("topic") or "").strip()[:300]
    script = (body.get("script") or "").strip()
    if not script:
        return jsonify(ok=False, error="script مطلوب"), 400
    job_id = secrets.token_hex(6)
    JOBS[job_id] = {"status": "queued", "topic": topic, "started": time.time()}
    with LOCK:
        QUEUE.append((job_id, topic, script))
    return jsonify(ok=True, id=job_id)


@app.get("/status")
def status():
    _auth()
    job = JOBS.get(request.args.get("id", ""))
    if not job:
        return jsonify(ok=False, error="مفيش job بالآيدي ده")
    return jsonify(ok=True, job={k: v for k, v in job.items() if k != "file"})


@app.get("/file")
def get_file():
    _auth()
    job = JOBS.get(request.args.get("id", ""))
    if not job or not job.get("file"):
        abort(404)
    return send_file(job["file"], mimetype="video/mp4", as_attachment=True,
                     download_name="zakai.mp4")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "7860")), threaded=True)
