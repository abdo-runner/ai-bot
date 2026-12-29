import asyncio, json, re
import edge_tts

TEXT = """في يوم من الأيام، كان في راجل بسيط جدًا، ما عندهوش لا فلوس ولا جاه ولا سلطة، بس عنده حاجة واحدة الناس كلها كانت بتتمناها، قلب طيب. وكان كل يوم الصبح وهو رايح شغله، بيعدّي على نفس الطريق، ويلاقي كلبة صغيرة واقفة على الرصيف، عطشانة وجعانة، ومحدش بيبص لها. الراجل ده كان بيوقف، يشتري لها حتة عيش، ويملأ لها طبق ميّة، ويقعد جنبها يستنى لحد ما تشرب وترتاح، وبعدين يكمل طريقه عادي، كأنه عمل حاجة مبتعملش. أصحابه كانوا بيضحكوا عليه، ويقولوا له إنت بتهدر وقتك ومجهودك على كلبة. وهو ما كانش بيرد، كان بيتبسم ويمشي. سنين عدت، والراجل مات، ومحدش في الدنيا كلها افتكره، غير الناس اللي كانت بتشوفه كل يوم وهو بيعمل الخير ده في السكات. وفي يوم القيامة، لما وقف قدام ربنا، والأعمال كلها اتعرضت، ما كانش في ولا عمل كبير يشفع له. فربنا سبحانه وتعالى قال: عبدي، أنا عارف، أنا شوفت. شوفت قلبك يوم ما سقيت الكلبة. ادخل الجنة. الخير مش لازم يكون كبير. ممكن يكون حتة عيش، أو طبق ميّة، أو كلمة حلوة. بس المهم تعملها، وأنت مش مستني حاجة من حد."""

COMBOS = [
    ("ar-EG-ShakirNeural", "-15%", "+0Hz"),
    ("ar-EG-ShakirNeural", "-10%", "+0Hz"),
    ("ar-EG-ShakirNeural", "+0%", "+0Hz"),
    ("ar-EG-SalmaNeural", "-10%", "+0Hz"),
]


async def try_one(voice, rate, pitch):
    com = edge_tts.Communicate(TEXT, voice, rate=rate, pitch=pitch)
    audio = bytearray()
    words = []
    async for chunk in com.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            words.append((chunk["offset"] / 1e7, chunk["duration"] / 1e7, chunk["text"]))
    if not audio or not words:
        raise RuntimeError("empty audio")
    return bytes(audio), words, voice, rate, pitch


async def main():
    last = None
    for voice, rate, pitch in COMBOS:
        for attempt in (1, 2):
            try:
                audio, words, v, r, p = await try_one(voice, rate, pitch)
                open("voice_one.mp3", "wb").write(audio)
                sents = [s.strip() for s in re.split(r"(?<=[.!؟])\s+", TEXT) if s.strip()]
                idx = 0
                out = []
                for s in sents:
                    n = len([w for w in s.split() if w])
                    chunk = words[idx:idx + n]
                    idx += n
                    if not chunk:
                        continue
                    out.append({"text": s, "start": round(chunk[0][0], 2),
                                "end": round(chunk[-1][0] + chunk[-1][1], 2), "words": n})
                total = words[-1][0] + words[-1][1]
                json.dump({"voice": v, "rate": r, "pitch": p, "total": round(total, 2),
                           "sentences": out}, open("voice_times.json", "w"),
                          ensure_ascii=False, indent=1)
                print("OK", v, r, p, "total", round(total, 2), "sentences", len(out))
                return
            except Exception as exc:
                last = f"{voice} {rate} {pitch} try{attempt}: {type(exc).__name__}: {exc}"
                print("FAIL", last, flush=True)
                await asyncio.sleep(3)
    raise SystemExit("all combos failed: " + str(last))

asyncio.run(main())
