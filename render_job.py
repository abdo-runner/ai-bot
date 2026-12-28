"""رندر فيديو زكاي على GitHub Actions — يبني الفيديو ويبعته لتليجرام في رسالة واحدة.

بيتنادى من الـworkflow عبر repository_dispatch، والمتغيرات جاية من client_payload.
"""
import json
import os
import sys
import time
import urllib.request

import cine

TOPIC = os.environ.get("TOPIC", "").strip() or "فكرة سريعة"
SCRIPT_TEXT = os.environ.get("SCRIPT_TEXT", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
CAPTION = os.environ.get("CAPTION", "").strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
STATUS_URL = os.environ.get("STATUS_URL", "").strip()
WORK = "/tmp/zakai-job"


def _post_status(payload):
    if not STATUS_URL:
        return
    try:
        req = urllib.request.Request(STATUS_URL, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as exc:  # noqa: BLE001
        print("status post failed:", type(exc).__name__, exc)


def _voice_gemini(text, path):
    """صوت Gemini TTS -> mp3."""
    import base64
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
            with urllib.request.urlopen(req, timeout=120) as resp:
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
            run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "s16le", "-ar", "24000",
                             "-ac", "1", "-i", raw, "-c:a", "libmp3lame", "-b:a", "128k", path])
            os.remove(raw)
            if run.returncode == 0 and os.path.getsize(path) > 2000:
                return True
        except Exception as exc:  # noqa: BLE001
            print(f"gemini tts {voice} failed: {type(exc).__name__}: {exc}", flush=True)
    return False


def _send_video(mp4, caption):
    """رسالة واحدة: فيديو + كابشن (multipart، من غير مكتبات زيادة)."""
    boundary = "----zakai%d" % int(time.time())
    parts = []
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n%s\r\n"
                  % (boundary, CHAT_ID)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n%s\r\n"
                  % (boundary, caption)).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"supports_streaming\"\r\n\r\n"
                  "true\r\n" % boundary).encode())
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"video\"; filename=\"zakai.mp4\"\r\n"
                  "Content-Type: video/mp4\r\n\r\n" % boundary).encode())
    with open(mp4, "rb") as fh:
        parts.append(fh.read())
    parts.append(("\r\n--%s--\r\n" % boundary).encode())
    body = b"".join(parts)
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendVideo" % BOT_TOKEN, data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode())


def main():
    started = time.time()
    os.makedirs(WORK, exist_ok=True)
    script = SCRIPT_TEXT or TOPIC
    catalog = cine.load_catalog()
    lines = cine.split_script(script)
    print("lines:", lines, flush=True)

    smoke = os.environ.get("SMOKE", "").strip() in ("1", "true", "yes")
    durations = []
    if smoke:
        print("SMOKE: بدون صوت — لقياس الرندر بس", flush=True)
        durations = [4.0 for _ in lines]
    else:
        for i, line in enumerate(lines):
            mp3 = os.path.join(WORK, "v%d.mp3" % i)
            if not _voice_gemini(line, mp3):
                raise SystemExit("الصوت فشل على السطر %d" % (i + 1))
            durations.append(cine.media_dur(mp3))
    print("voice done in", round(time.time() - started, 1), "s", flush=True)

    video, scenes = cine.build(script, TOPIC, catalog, WORK, voice_lines=durations)
    parts = []
    for s in scenes:
        wav = os.path.join(WORK, "a%d.wav" % s["i"])
        if smoke:
            cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i",
                       "anullsrc=r=48000:cl=stereo", "-t", str(s["dur"]), wav])
        else:
            cine.fit_audio(os.path.join(WORK, "v%d.mp3" % s["i"]), s["dur"], wav)
        parts.append(wav)
    alist = os.path.join(WORK, "alist.txt")
    with open(alist, "w") as fh:
        for item in parts:
            fh.write("file '%s'\n" % item)
    audio = os.path.join(WORK, "voice.m4a")
    cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", alist,
               "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2", audio])
    mp4 = os.path.join(WORK, "final.mp4")
    cine.mux(video, audio, mp4)

    ok, problems, metrics = cine.verify(mp4, scenes, WORK)
    report = {"ok": ok, "problems": problems, "scenes": metrics,
              "seconds": round(time.time() - started, 1),
              "mb": round(os.path.getsize(mp4) / 1048576, 2)}
    print(json.dumps(report, ensure_ascii=False), flush=True)
    if not ok:
        _post_status({"status": "gate_failed", "problems": problems})
        raise SystemExit("بوابة الجودة راسبة: " + "; ".join(problems[:3]))

    if CHAT_ID and BOT_TOKEN:
        _send_video(mp4, CAPTION[:1000])
        print("sent to telegram", flush=True)
    _post_status({"status": "done", "report": report})


main()
