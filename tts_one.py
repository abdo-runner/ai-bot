import asyncio, json, re, sys
import edge_tts

TEXT = """في يوم من الأيام، كان في راجل بسيط جدًا، ما عندهوش لا فلوس ولا جاه ولا سلطة، بس عنده حاجة واحدة الناس كلها كانت بتتمناها، قلب طيب. وكان كل يوم الصبح وهو رايح شغله، بيعدّي على نفس الطريق، ويلاقي كلبة صغيرة واقفة على الرصيف، عطشانة وجعانة، ومحدش بيبص لها. الراجل ده كان بيوقف، يشتري لها حتة عيش، ويملأ لها طبق ميّة، ويقعد جنبها يستنى لحد ما تشرب وترتاح، وبعدين يكمل طريقه عادي، كأنه عمل حاجة مبتعملش. أصحابه كانوا بيضحكوا عليه، ويقولوا له إنت بتهدر وقتك ومجهودك على كلبة. وهو ما كانش بيرد، كان بيتبسم ويمشي. سنين عدت، والراجل مات، ومحدش في الدنيا كلها افتكره، غير الناس اللي كانت بتشوفه كل يوم وهو بيعمل الخير ده في السكات. وفي يوم القيامة، لما وقف قدام ربنا، والأعمال كلها اتعرضت، ما كانش في ولا عمل كبير يشفع له. فربنا سبحانه وتعالى قال: عبدي، أنا عارف، أنا شوفت. شوفت قلبك يوم ما سقيت الكلبة. ادخل الجنة. الخير مش لازم يكون كبير. ممكن يكون حتة عيش، أو طبق ميّة، أو كلمة حلوة. بس المهم تعملها، وأنت مش مستني حاجة من حد."""

VOICE = "ar-EG-ShakirNeural"
RATE = "-18%"
PITCH = "-2Hz"

async def main():
    com = edge_tts.Communicate(TEXT, VOICE, rate=RATE, pitch=PITCH)
    audio = bytearray()
    words = []
    async for chunk in com.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            words.append((chunk["offset"]/1e7, chunk["duration"]/1e7, chunk["text"]))
    open("voice_one.mp3","wb").write(bytes(audio))
    # sentences
    sents = [s.strip() for s in re.split(r'(?<=[.!؟])\s+', TEXT) if s.strip()]
    idx = 0
    out = []
    for s in sents:
        n = len([w for w in s.split() if w])
        chunk = words[idx:idx+n]
        idx += n
        if not chunk: continue
        start = chunk[0][0]
        end = chunk[-1][0] + chunk[-1][1]
        out.append({"text": s, "start": round(start,2), "end": round(end,2), "words": n})
    total = words[-1][0]+words[-1][1] if words else 0
    json.dump({"voice":VOICE,"rate":RATE,"pitch":PITCH,"total":round(total,2),"sentences":out},
              open("voice_times.json","w"), ensure_ascii=False, indent=1)
    print("total", round(total,2), "sentences", len(out), "words", len(words))

asyncio.run(main())
