"""Gemini TTS: نداء واحد متصل للنص كله + توقيتات الجمل من الوقفات الحقيقية.

الكوتة المجانية بس. أي رد فيه quota/ billing → السكربت يقف ويطبع السبب.
"""
import base64, json, os, re, subprocess, sys, urllib.request, wave

TEXT = """في يوم من الأيام، كان في راجل بسيط جدًا، ما عندهوش لا فلوس ولا جاه ولا سلطة، بس عنده حاجة واحدة الناس كلها كانت بتتمناها، قلب طيب. وكان كل يوم الصبح وهو رايح شغله، بيعدّي على نفس الطريق، ويلاقي كلبة صغيرة واقفة على الرصيف، عطشانة وجعانة، ومحدش بيبص لها. الراجل ده كان بيوقف، يشتري لها حتة عيش، ويملأ لها طبق ميّة، ويقعد جنبها يستنى لحد ما تشرب وترتاح، وبعدين يكمل طريقه عادي، كأنه عمل حاجة مبتعملش. أصحابه كانوا بيضحكوا عليه، ويقولوا له إنت بتهدر وقتك ومجهودك على كلبة. وهو ما كانش بيرد، كان بيتبسم ويمشي. سنين عدت، والراجل مات، ومحدش في الدنيا كلها افتكره، غير الناس اللي كانت بتشوفه كل يوم وهو بيعمل الخير ده في السكات. وفي يوم القيامة، لما وقف قدام ربنا، والأعمال كلها اتعرضت، ما كانش في ولا عمل كبير يشفع له. فربنا سبحانه وتعالى قال: عبدي، أنا عارف، أنا شوفت. شوفت قلبك يوم ما سقيت الكلبة. ادخل الجنة. الخير مش لازم يكون كبير. ممكن يكون حتة عيش، أو طبق ميّة، أو كلمة حلوة. بس المهم تعملها، وأنت مش مستني حاجة من حد."""

MODEL = "gemini-2.5-flash-preview-tts"
VOICE = os.environ.get("TTS_VOICE", "Charon")
STYLE = ("اقرأ النص ده بصوت راجل مصري دافي، أسلوب حكاية مش نشرة. "
         "إيقاع بطيء ومريح، وقفة قصيرة عند النقط، ووقفة أطول في الآخر. "
         "من غير مبالغة ولا تمثيل زيادة.")


def call_gemini(key):
    body = {
        "contents": [{"parts": [{"text": STYLE + "\n\n" + TEXT}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": VOICE}}},
        },
    }
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent?key={key}",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode())


def main():
    key = (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        print("NO KEY"); sys.exit(2)
    try:
        data = call_gemini(key)
    except Exception as exc:
        print("CALL FAILED:", type(exc).__name__, str(exc)[:400]); sys.exit(3)
    try:
        part = data["candidates"][0]["content"]["parts"][0]
        pcm_b64 = part["inlineData"]["data"]
        mime = part["inlineData"].get("mimeType", "")
    except Exception:
        print("BAD RESPONSE:", json.dumps(data)[:600]); sys.exit(4)
    pcm = base64.b64decode(pcm_b64)
    rate = 24000
    m = re.search(r"rate=(\d+)", mime)
    if m:
        rate = int(m.group(1))
    with wave.open("voice_one.wav", "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(pcm)
    dur = len(pcm) / 2.0 / rate
    print("OK voice", VOICE, "dur", round(dur, 2), "rate", rate, "bytes", len(pcm))

    # توقيتات: نقيس الوقفات الحقيقية ونطابقها بالجمل بالترتيب
    sents = [s.strip() for s in re.split(r"(?<=[.!؟])\s+", TEXT) if s.strip()]
    try:
        out = subprocess.run(["ffmpeg", "-v", "info", "-i", "voice_one.wav", "-af",
                              "silencedetect=noise=-32dB:d=0.18", "-f", "null", "-"],
                             capture_output=True, text=True).stderr
        cuts = []
        for line in out.splitlines():
            mm = re.search(r"silence_end: ([0-9.]+)", line)
            if mm:
                cuts.append(float(mm.group(1)))
    except Exception:
        cuts = []
    bounds = [0.0] + [c for c in cuts if 0.2 < c < dur - 0.2] + [dur]
    rows = []
    if len(bounds) - 1 == len(sents):
        for i, s in enumerate(sents):
            rows.append({"text": s, "start": round(bounds[i], 2), "end": round(bounds[i + 1], 2)})
        method = "silence"
    else:
        total_chars = sum(len(s) for s in sents) or 1
        t = 0.0
        for s in sents:
            d = dur * len(s) / total_chars
            rows.append({"text": s, "start": round(t, 2), "end": round(t + d, 2)})
            t += d
        method = "proportional"
    json.dump({"voice": VOICE, "model": MODEL, "total": round(dur, 2), "method": method,
               "sentences": rows}, open("voice_times.json", "w"), ensure_ascii=False, indent=1)
    print("timings", method, "sentences", len(rows))


if __name__ == "__main__":
    main()
