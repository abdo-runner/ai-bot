"""يعالج كتالوج اللقطات مرة واحدة وقت البناء: 720×1280، 24fps، الجرّيد والفينييت
والحبيبات وKen Burns محروقين جوّه الكليب. وقت الطلب يبقى الشغل: concat + نص + صوت.

الاستخدام: python prep_catalog.py [حد أقصى للقطات]
"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import cine

OUT_DIR = os.environ.get("PREP_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                   "catalog", "prepped"))
LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PREP_LIMIT", "0"))
# سقف صلب: تجهيز أكتر من ١٢ لقطة بيطوّل البناء من غير فايدة (أقصى فيديو ١٠ مشاهد)
LIMIT = min(LIMIT, 12) if LIMIT else 12


def bake(src, dst, seconds=8.0):
    """قص + سكيل + جرّيد + فينييت + حبيبات + Ken Burns، مرة واحدة."""
    dur = cine.media_dur(src)
    take = min(seconds, max(3.0, dur - 0.2))
    grain = os.path.join(OUT_DIR, "_grain.png")
    if not os.path.exists(grain):
        from PIL import Image
        g = Image.effect_noise((cine.W, cine.H), 22).convert("L").point(
            lambda v: 128 + (v - 128) // 3)
        g.convert("RGB").save(grain)
    vf = (
        "fps=%d,scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
        "zoompan=z='min(1.0+0.0006*on,1.04)':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        ":s=%dx%d:fps=%d,"
        "eq=contrast=1.07:brightness=-0.015:saturation=0.90:gamma=0.94,"
        "colorbalance=rs=.03:gs=.005:bs=-.03:rh=.05:gh=.015:bh=-.05,"
        "vignette=PI/4.8,setsar=1[base];"
        "[base][1:v]blend=all_mode=overlay:all_opacity=0.10,format=yuv420p[v]"
        % (cine.FPS, cine.RW, cine.RH, cine.RW, cine.RH, cine.RW, cine.RH, cine.FPS)
    )
    run = cine._run([cine.ffmpeg_exe(), "-v", "error", "-y", "-threads", "1",
                     "-filter_threads", "1", "-ss", "0.2", "-t", str(take), "-i", src,
                     "-loop", "1", "-i", grain, "-t", str(take),
                     "-filter_complex", vf, "-map", "[v]", "-an", "-threads", "1",
                     "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27", dst])
    if run.returncode != 0:
        raise RuntimeError(run.stderr[-300:])


def pick(catalog, limit):
    """اختيار متوازن: أكبر عدد ممكن من التصنيفات، لكل تصنيف عدد متساوي."""
    if not limit:
        return sorted(catalog)
    by_tag = {}
    for cid, item in catalog.items():
        for tag in item.get("tags", []) or ["misc"]:
            by_tag.setdefault(tag, []).append(cid)
    for tag in by_tag:
        by_tag[tag].sort(key=lambda c: -catalog[c].get("h", 0))
    chosen, round_no = [], 0
    while len(chosen) < limit:
        added = False
        for tag in sorted(by_tag):
            bucket = by_tag[tag]
            if round_no < len(bucket):
                cid = bucket[round_no]
                if cid not in chosen:
                    chosen.append(cid)
                    added = True
                    if len(chosen) >= limit:
                        break
        if not added:
            break
        round_no += 1
    return chosen


def one(cid, catalog):
    dst = os.path.join(OUT_DIR, "%s.mp4" % cid)
    if os.path.exists(dst) and os.path.getsize(dst) > 50000:
        return cid, "cached"
    tmp = os.path.join(OUT_DIR, "_src_%s.mp4" % cid)
    try:
        cine.download_clip(catalog[cid]["url"], tmp, timeout=45)
        bake(tmp, dst)
        return cid, "ok"
    except Exception as exc:  # noqa: BLE001
        return cid, "fail: %s" % str(exc)[:120]
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    catalog = cine.load_catalog()
    ids = pick(catalog, LIMIT)
    print("prepping %d clips" % len(ids), flush=True)
    done = 0
    workers = int(os.environ.get("PREP_WORKERS", "4"))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for cid, status in ex.map(lambda c: one(c, catalog), ids):
            if status in ("ok", "cached"):
                done += 1
            else:
                print("skip %s: %s" % (cid, status), flush=True)
    print("done: %d/%d" % (done, len(ids)))


if __name__ == "__main__":
    main()
