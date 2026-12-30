"""ZakAI cinematic video pipeline — the only render path.

Real stock footage (Pexels CDN) + cinematic grade + Arabic display text placed in a
measured calm area, plus a post-render quality gate. If footage or the gate fails,
the job fails loudly; there is no flat-graphics fallback.
"""
import gc
import json
import math
import os
import re
import shutil
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

W = int(os.environ.get("CINE_W", "720"))      # 720×1280 — الجودة آخر حاجة تنزل
H = int(os.environ.get("CINE_H", "1280"))
RW = int(os.environ.get("CINE_RW", str(W)))   # رندر بمقاس النهائي مباشرة
RH = int(os.environ.get("CINE_RH", str(H)))
MARGIN = int(W * 0.08)      # ٨٪ من العرض
MAXW = W - 2 * MARGIN
HOOK_FONT = int(W * 0.096)
BODY_FONT = int(W * 0.078)
MIN_FONT = int(W * 0.045)
FPS = int(os.environ.get("CINE_FPS", "20"))
TEXT_RGB = (250, 248, 244)
TEXT_LUM = 0.93

SCENE_MIN, SCENE_MAX = 3.5, 4.5
MIN_MOTION = 5.0
MIN_CONTRAST = 4.5
MAX_SCENES = int(os.environ.get("CINE_MAX_SCENES", "2"))
MAX_SCENES_HARD = int(os.environ.get("CINE_MAX_SCENES_HARD", "14"))

PREP_DIR = os.environ.get("PREP_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                   "catalog", "prepped"))
# كاش على القرص: الكليب المنزّل والمقاييس بتتحفظ مرة واحدة وتتستخدم بعد كده
CACHE_DIR = os.environ.get("CINE_CACHE", os.path.join(tempfile.gettempdir(), "cine_cache"))
_METRICS = {"path": os.path.join(CACHE_DIR, "metrics.json"), "data": None}


def _metrics_path():
    return _METRICS["path"]


def metrics_load():
    if _METRICS["data"] is None:
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(_METRICS["path"], encoding="utf-8") as fh:
                _METRICS["data"] = json.load(fh)
        except Exception:  # noqa: BLE001
            _METRICS["data"] = {}
    return _METRICS["data"]


def metrics_put(key, mv, lum):
    data = metrics_load()
    data[key] = {"motion": round(float(mv), 2), "lum": round(float(lum), 1)}
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _METRICS["path"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, _METRICS["path"])
    except Exception:  # noqa: BLE001
        pass


def metrics_get(key):
    return metrics_load().get(key)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

TAG_HINTS = [
    (("مطر", "شتا", "شتي", "برد", "مزن"), ["rain window night", "night city rain"]),
    (("نار", "لهب", "حرق", "حرارة", "دفا"), ["fire flames dark"]),
    (("بحر", "موج", "مياه", "ماء", "نهر"), ["ocean night waves"]),
    (("نجوم", "سما", "سماء", "قمر", "ليل", "سكون"), ["desert night stars", "moody night"]),
    (("جامع", "مسجد", "صلاة", "دعاء", "دين", "ربنا", "الله", "ايمان"), ["mosque night", "misbaha"]),
    (("مدينة", "شارع", "عربية", "طريق", "سفر", "قهوة"), ["night city rain", "street lamp night"]),
    (("نوح", "طوفان", "فلك", "سفين", "سفينة", "خشب", "غرق", "ميه", "مياه"),
     ["boat night water", "ocean night waves", "mosque night"]),
    (("صحرا", "صحراء", "قمر", "نجوم", "سما", "سماء"), ["desert night sky", "mosque night"]),
    (("شجر", "غابة", "ضباب", "طبيعة", "هدوء"), ["fog forest night"]),
    (("شمعة", "نور", "ضوء", "ذكرى", "حزن"), ["candle dark", "smoke dark background"]),
]
TAG_FALLBACK = ["moody night", "street lamp night", "ocean night waves", "fog forest night",
                "mosque night", "candle dark"]


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def peak_mb():
    """أعلى ذاكرة استخدمتها العملية (ميجا) — لقياس الضغط على السيرفر."""
    try:
        import resource
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)
    except Exception:  # noqa: BLE001
        return -1.0


def ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return "ffmpeg"


def ffprobe_exe():
    guess = os.path.join(os.path.dirname(ffmpeg_exe()), "ffprobe")
    return guess if os.path.exists(guess) else "ffprobe"


def media_dur(path):
    out = _run([ffprobe_exe(), "-v", "error", "-show_entries", "format=duration",
                "-of", "default=nw=1:nk=1", path]).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


# ---------------------------------------------------------------- catalog
# كتالوج اللقطات مدمج جوه الملف: لقطات Pexels عمودية اتشافت واحدة واحدة،
# ومفيش فيها لوجو براند ولا رمز ديني غير إسلامي (المستبعد في cine_blocked.json).
CATALOG_JSON = r'''{"10225518":{"id":"10225518","url":"https://videos.pexels.com/video-files/10225518/10225518-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["street lamp night"]},"10361654":{"id":"10361654","url":"https://videos.pexels.com/video-files/10361654/10361654-hd_1080_1920_25fps.mp4","w":1080,"h":1920,"fps":25,"tags":["moody night","ocean night waves"]},"10516473":{"id":"10516473","url":"https://videos.pexels.com/video-files/10516473/10516473-hd_1078_1918_30fps.mp4","w":1078,"h":1918,"fps":30,"tags":["street lamp night"]},"10967332":{"id":"10967332","url":"https://videos.pexels.com/video-files/10967332/10967332-uhd_2160_3840_25fps.mp4","w":2160,"h":3840,"fps":25,"tags":["moody night"]},"11210464":{"id":"11210464","url":"https://videos.pexels.com/video-files/11210464/11210464-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fire flames dark"]},"11210468":{"id":"11210468","url":"https://videos.pexels.com/video-files/11210468/11210468-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fire flames dark"]},"11210470":{"id":"11210470","url":"https://videos.pexels.com/video-files/11210470/11210470-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fire flames dark"]},"11267669":{"id":"11267669","url":"https://videos.pexels.com/video-files/11267669/11267669-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["candle dark"]},"11888528":{"id":"11888528","url":"https://videos.pexels.com/video-files/11888528/11888528-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["ocean night waves"]},"12107199":{"id":"12107199","url":"https://videos.pexels.com/video-files/12107199/12107199-hd_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["moody night"]},"16420406":{"id":"16420406","url":"https://videos.pexels.com/video-files/16420406/16420406-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["night city rain"]},"16613695":{"id":"16613695","url":"https://videos.pexels.com/video-files/16613695/16613695-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fog forest night"]},"18586510":{"id":"18586510","url":"https://videos.pexels.com/video-files/18586510/18586510-hd_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["fog forest night"]},"18586512":{"id":"18586512","url":"https://videos.pexels.com/video-files/18586512/18586512-hd_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["fog forest night"]},"18953366":{"id":"18953366","url":"https://videos.pexels.com/video-files/18953366/18953366-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["mosque night"]},"19036346":{"id":"19036346","url":"https://videos.pexels.com/video-files/19036346/19036346-uhd_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["smoke dark background"]},"19157961":{"id":"19157961","url":"https://videos.pexels.com/video-files/19157961/19157961-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fog forest night","moody night","street lamp night"]},"19157962":{"id":"19157962","url":"https://videos.pexels.com/video-files/19157962/19157962-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fog forest night"]},"19157965":{"id":"19157965","url":"https://videos.pexels.com/video-files/19157965/19157965-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fog forest night"]},"19752304":{"id":"19752304","url":"https://videos.pexels.com/video-files/19752304/19752304-uhd_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["fog forest night"]},"19765526":{"id":"19765526","url":"https://videos.pexels.com/video-files/19765526/19765526-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["street lamp night"]},"19997487":{"id":"19997487","url":"https://videos.pexels.com/video-files/19997487/19997487-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["candle dark"]},"20087585":{"id":"20087585","url":"https://videos.pexels.com/video-files/20087585/20087585-uhd_1296_2304_30fps.mp4","w":1296,"h":2304,"fps":30,"tags":["fog forest night"]},"20349619":{"id":"20349619","url":"https://videos.pexels.com/video-files/20349619/20349619-uhd_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["mosque night"]},"20540594":{"id":"20540594","url":"https://videos.pexels.com/video-files/20540594/20540594-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["moody night","street lamp night"]},"20690004":{"id":"20690004","url":"https://videos.pexels.com/video-files/20690004/20690004-uhd_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["mosque night"]},"26244192":{"id":"26244192","url":"https://videos.pexels.com/video-files/26244192/11942604_1440_2560_30fps.mp4","w":1440,"h":2560,"fps":30,"tags":["moody night"]},"27109630":{"id":"27109630","url":"https://videos.pexels.com/video-files/27109630/12074968_1080_1920_25fps.mp4","w":1080,"h":1920,"fps":25,"tags":["fire flames dark"]},"27546122":{"id":"27546122","url":"https://videos.pexels.com/video-files/27546122/12164576_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["fog forest night"]},"29555838":{"id":"29555838","url":"https://videos.pexels.com/video-files/29555838/12722496_1080_1920_25fps.mp4","w":1080,"h":1920,"fps":25,"tags":["candle dark"]},"30169690":{"id":"30169690","url":"https://videos.pexels.com/video-files/30169690/12937121_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["night city rain"]},"30762715":{"id":"30762715","url":"https://videos.pexels.com/video-files/30762715/13158796_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fog forest night"]},"31059898":{"id":"31059898","url":"https://videos.pexels.com/video-files/31059898/13274118_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["moody night"]},"31622655":{"id":"31622655","url":"https://videos.pexels.com/video-files/31622655/13473037_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["rain window night"]},"31987734":{"id":"31987734","url":"https://videos.pexels.com/video-files/31987734/13631446_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["candle dark"]},"32277681":{"id":"32277681","url":"https://videos.pexels.com/video-files/32277681/13765334_1080_1920_50fps.mp4","w":1080,"h":1920,"fps":50,"tags":["fog forest night"]},"33997119":{"id":"33997119","url":"https://videos.pexels.com/video-files/33997119/14422167_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["candle dark"]},"34493927":{"id":"34493927","url":"https://videos.pexels.com/video-files/34493927/14615306_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fire flames dark"]},"34625815":{"id":"34625815","url":"https://videos.pexels.com/video-files/34625815/14674512_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["street lamp night"]},"34841857":{"id":"34841857","url":"https://videos.pexels.com/video-files/34841857/14769380_2160_3840_25fps.mp4","w":2160,"h":3840,"fps":25,"tags":["mosque night"]},"34928699":{"id":"34928699","url":"https://videos.pexels.com/video-files/34928699/14795106_2160_3840_25fps.mp4","w":2160,"h":3840,"fps":25,"tags":["mosque night"]},"34969199":{"id":"34969199","url":"https://videos.pexels.com/video-files/34969199/14813142_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["candle dark"]},"35133765":{"id":"35133765","url":"https://videos.pexels.com/video-files/35133765/14883775_1440_2322_25fps.mp4","w":1440,"h":2322,"fps":25,"tags":["candle dark"]},"35180823":{"id":"35180823","url":"https://videos.pexels.com/video-files/35180823/14904103_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["night city rain"]},"35181678":{"id":"35181678","url":"https://videos.pexels.com/video-files/35181678/14904577_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["moody night"]},"35213341":{"id":"35213341","url":"https://videos.pexels.com/video-files/35213341/14917259_1440_1920_28fps.mp4","w":1440,"h":1920,"fps":28,"tags":["rain window night"]},"35502214":{"id":"35502214","url":"https://videos.pexels.com/video-files/35502214/15039931_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["street lamp night"]},"35621441":{"id":"35621441","url":"https://videos.pexels.com/video-files/35621441/15095999_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["rain window night"]},"36095633":{"id":"36095633","url":"https://videos.pexels.com/video-files/36095633/15307786_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["candle dark"]},"36202041":{"id":"36202041","url":"https://videos.pexels.com/video-files/36202041/15352190_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["mosque night"]},"36271445":{"id":"36271445","url":"https://videos.pexels.com/video-files/36271445/15381500_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["mosque night"]},"36359644":{"id":"36359644","url":"https://videos.pexels.com/video-files/36359644/15421556_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["street lamp night"]},"36562813":{"id":"36562813","url":"https://videos.pexels.com/video-files/36562813/15502134_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["fire flames dark"]},"36620620":{"id":"36620620","url":"https://videos.pexels.com/video-files/36620620/15526223_1440_2560_30fps.mp4","w":1440,"h":2560,"fps":30,"tags":["moody night","night city rain"]},"36637656":{"id":"36637656","url":"https://videos.pexels.com/video-files/36637656/15533127_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["fog forest night"]},"36747696":{"id":"36747696","url":"https://videos.pexels.com/video-files/36747696/15573794_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["street lamp night"]},"37700771":{"id":"37700771","url":"https://videos.pexels.com/video-files/37700771/15985586_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["rain window night"]},"38817504":{"id":"38817504","url":"https://videos.pexels.com/video-files/38817504/16499911_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["mosque night"]},"39004498":{"id":"39004498","url":"https://videos.pexels.com/video-files/39004498/16596699_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["rain window night"]},"39571343":{"id":"39571343","url":"https://videos.pexels.com/video-files/39571343/16865615_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["mosque night"]},"40317145":{"id":"40317145","url":"https://videos.pexels.com/video-files/40317145/17222206_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["fire flames dark"]},"40429172":{"id":"40429172","url":"https://videos.pexels.com/video-files/40429172/17275380_1080_1920_60fps.mp4","w":1080,"h":1920,"fps":60,"tags":["candle dark"]},"40732120":{"id":"40732120","url":"https://videos.pexels.com/video-files/40732120/17398865_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fog forest night"]},"40791745":{"id":"40791745","url":"https://videos.pexels.com/video-files/40791745/17423721_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["moody night","street lamp night"]},"40803904":{"id":"40803904","url":"https://videos.pexels.com/video-files/40803904/17434760_2160_3840_25fps.mp4","w":2160,"h":3840,"fps":25,"tags":["mosque night"]},"41801165":{"id":"41801165","url":"https://videos.pexels.com/video-files/41801165/17911994_1080_1920_24fps.mp4","w":1080,"h":1920,"fps":24,"tags":["candle dark"]},"41909765":{"id":"41909765","url":"https://videos.pexels.com/video-files/41909765/17955341_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["fog forest night"]},"6010701":{"id":"6010701","url":"https://videos.pexels.com/video-files/6010701/6010701-uhd_1440_2560_25fps.mp4","w":1440,"h":2560,"fps":25,"tags":["mosque night"]},"6024557":{"id":"6024557","url":"https://videos.pexels.com/video-files/6024557/6024557-uhd_2160_3840_30fps.mp4","w":2160,"h":3840,"fps":30,"tags":["street lamp night"]},"6440516":{"id":"6440516","url":"https://videos.pexels.com/video-files/6440516/6440516-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["fire flames dark"]},"7311792":{"id":"7311792","url":"https://videos.pexels.com/video-files/7311792/7311792-uhd_2160_3744_30fps.mp4","w":2160,"h":3744,"fps":30,"tags":["smoke dark background"]},"9494245":{"id":"9494245","url":"https://videos.pexels.com/video-files/9494245/9494245-hd_720_1280_30fps.mp4","w":720,"h":1280,"fps":30,"tags":["rain window night"]},"10943542":{"id":"10943542","url":"https://videos.pexels.com/video-files/10943542/10943542-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["misbaha","hands","moody night"]},"18652924":{"id":"18652924","url":"https://videos.pexels.com/video-files/18652924/18652924-uhd_2160_3840_25fps.mp4","w":2160,"h":3840,"fps":25,"tags":["boat night water"]},"38986463":{"id":"38986463","url":"https://videos.pexels.com/video-files/38986463/16586488_2160_3840_24fps.mp4","w":2160,"h":3840,"fps":24,"tags":["boat night water"]},"39598550":{"id":"39598550","url":"https://videos.pexels.com/video-files/39598550/16879606_3840_2160_25fps.mp4","w":3840,"h":2160,"fps":25,"tags":["boat night water"]},"39598563":{"id":"39598563","url":"https://videos.pexels.com/video-files/39598563/16879621_3840_2160_25fps.mp4","w":3840,"h":2160,"fps":25,"tags":["boat night water"]},"9999650":{"id":"9999650","url":"https://videos.pexels.com/video-files/9999650/9999650-hd_1080_1920_30fps.mp4","w":1080,"h":1920,"fps":30,"tags":["boat night water"]},"2785127":{"id":"2785127","url":"https://videos.pexels.com/video-files/2785127/2785127-hd_1920_1080_30fps.mp4","w":1920,"h":1080,"fps":30,"tags":["boat night water"]},"6010697":{"id":"6010697","url":"https://videos.pexels.com/video-files/6010697/6010697-uhd_2160_3840_25fps.mp4","w":2160,"h":3840,"fps":25,"tags":["mosque night"]},"6010699":{"id":"6010699","url":"https://videos.pexels.com/video-files/6010699/6010699-uhd_3840_2160_25fps.mp4","w":3840,"h":2160,"fps":25,"tags":["mosque night"]},"10529751":{"id":"10529751","url":"https://videos.pexels.com/video-files/10529751/10529751-hd_2084_1440_30fps.mp4","w":2084,"h":1440,"fps":30,"tags":["candle dark"]},"38043823":{"id":"38043823","url":"https://videos.pexels.com/video-files/38043823/16147668_3840_2160_24fps.mp4","w":3840,"h":2160,"fps":24,"tags":["candle dark"]},"41424805":{"id":"41424805","url":"https://videos.pexels.com/video-files/41424805/17761429_3840_2160_30fps.mp4","w":3840,"h":2160,"fps":30,"tags":["candle dark"]},"5767251":{"id":"5767251","url":"https://videos.pexels.com/video-files/5767251/5767251-uhd_3840_2160_30fps.mp4","w":3840,"h":2160,"fps":30,"tags":["candle dark"]},"13141960":{"id":"13141960","url":"https://videos.pexels.com/video-files/13141960/13141960-uhd_3840_2160_30fps.mp4","w":3840,"h":2160,"fps":30,"tags":["fog forest night"]},"15086969":{"id":"15086969","url":"https://videos.pexels.com/video-files/15086969/15086969-uhd_3840_2160_30fps.mp4","w":3840,"h":2160,"fps":30,"tags":["fog forest night"]},"18572992":{"id":"18572992","url":"https://videos.pexels.com/video-files/18572992/uhd_30fps.mp4","w":0,"h":0,"fps":0,"tags":["fog forest night"]},"28462207":{"id":"28462207","url":"https://videos.pexels.com/video-files/28462207/12391059_2160_3840_60fps.mp4","w":2160,"h":3840,"fps":60,"tags":["fog forest night"]},"17808870":{"id":"17808870","url":"https://videos.pexels.com/video-files/17808870/17808870-uhd_3840_2160_30fps.mp4","w":3840,"h":2160,"fps":30,"tags":["desert night sky"]},"27952578":{"id":"27952578","url":"https://videos.pexels.com/video-files/27952578/12271959_1920_1080_30fps.mp4","w":1920,"h":1080,"fps":30,"tags":["desert night sky"]},"4578034":{"id":"4578034","url":"https://videos.pexels.com/video-files/4578034/4578034-uhd_4096_2160_24fps.mp4","w":4096,"h":2160,"fps":24,"tags":["desert night sky"]}}'''


def load_catalog(path=None):
    if path:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    here = os.path.dirname(os.path.abspath(__file__))
    side = os.path.join(here, "cine_catalog.json")
    if os.path.exists(side):
        with open(side, encoding="utf-8") as fh:
            return json.load(fh)
    return json.loads(CATALOG_JSON)


def tags_for(topic, script=""):
    text = (topic or "") + " " + (script or "")
    picked = []
    for words, tags in TAG_HINTS:
        if any(w in text for w in words):
            picked.extend(t for t in tags if t not in picked)
    return picked or list(TAG_FALLBACK)


def pick_clips(catalog, tags, count, used=None):
    used = set(used or ())
    scored = []
    for cid, item in catalog.items():
        if cid in used:
            continue
        hits = sum(1 for t in tags if t in item.get("tags", []))
        scored.append((hits, item.get("h", 0), cid, item))
    scored.sort(key=lambda r: (-r[0], -r[1], r[2]))
    return [row[3] for row in scored[:max(count * 2, count + 3)]]


def download_clip(url, path, timeout=120):
    # لو الكليب اتنزّل قبل كده في نفس النسخة، بنستخدمه من الكاش بدل تنزيل جديد
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        cached = os.path.join(CACHE_DIR, os.path.basename(path))
        if os.path.exists(cached) and os.path.getsize(cached) > 200000:
            if os.path.abspath(cached) != os.path.abspath(path):
                shutil.copyfile(cached, path)
            return path
    except Exception:  # noqa: BLE001
        cached = None
    run = _run(["curl", "-sL", "--max-time", str(timeout), "-A", UA, url, "-o", path])
    if run.returncode != 0 or not os.path.exists(path) or os.path.getsize(path) < 200000:
        raise RuntimeError("تحميل اللقطة فشل: %s" % url)
    try:
        if cached:
            shutil.copyfile(path, cached)
    except Exception:  # noqa: BLE001
        pass
    return path


def frame_lum(clip, t):
    out = "/tmp/_lum.png"
    _run([ffmpeg_exe(), "-v", "error", "-y", "-ss", str(t), "-i", clip, "-frames:v", "1",
          "-vf", "scale=135:240", out])
    if not os.path.exists(out):
        return 0.0
    return float(np.asarray(Image.open(out).convert("L"), dtype=np.float32).mean())


def fit_audio(mp3, target, out_wav):
    """يظبط طول الكلام على مدة المشهد: سكوت لو قصير، تسريع خفيف لو طويل (من غير قص)."""
    voice = media_dur(mp3)
    if voice <= 0:
        raise RuntimeError("صوت فاضي: " + mp3)
    tempo = voice / max(0.8, target - 0.25)
    af = "apad=pad_dur=%s" % round(max(0.0, target - voice), 2)
    if tempo > 1.03:
        af = "atempo=%s,%s" % (round(min(tempo, 1.35), 3), af)
    run = _run([ffmpeg_exe(), "-v", "error", "-y", "-i", mp3, "-af", af, out_wav])
    if run.returncode != 0:
        raise RuntimeError("تجهيز الصوت فشل: " + run.stderr[-300:])
    return out_wav


def motion_score(clip, ss, dur):
    frames = []
    for t in (ss + 0.3, ss + max(0.4, dur - 0.3)):
        out = "/tmp/_motion_%d.png" % len(frames)
        _run([ffmpeg_exe(), "-v", "error", "-y", "-ss", str(t), "-i", clip, "-frames:v", "1",
              "-vf", "scale=270:480", out])
        if not os.path.exists(out):
            return 0.0
        frames.append(np.asarray(Image.open(out).convert("L"), dtype=np.float32))
    return float(np.abs(frames[0] - frames[1]).mean())


# ---------------------------------------------------------------- text
def _rel_lum(mean255):
    v = mean255 / 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def contrast_against(mean255):
    return (TEXT_LUM + 0.05) / (_rel_lum(mean255) + 0.05)


def _wrap(draw, txt, font):
    words = txt.split()
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        bb = draw.textbbox((0, 0), trial, font=font, direction="rtl", anchor="la")
        if bb[2] - bb[0] <= MAXW or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit_text(draw, txt, start_size):
    size = start_size
    font, lines = None, [txt]
    while size >= MIN_FONT:
        font = ImageFont.truetype(font_file(), size)
        lines = _wrap(draw, txt, font)
        widest = 0
        for line in lines:
            bb = draw.textbbox((0, 0), line, font=font, direction="rtl", anchor="la")
            widest = max(widest, bb[2] - bb[0])
        no_widow = len(lines) <= 1 or len(lines[-1].split()) >= 2
        if widest <= MAXW and len(lines) <= 3 and no_widow:
            return font, size, lines
        size -= 4
    return font, size, lines


FONT_URL = ("https://raw.githubusercontent.com/google/fonts/main/ofl/amiri/Amiri-Bold.ttf")


def font_file():
    """خط عربي حقيقي: نسخة جانب الكود، وإلا تنزيل مرة واحدة وتخزينها."""
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Amiri-Bold.ttf")
    if os.path.exists(local):
        return local
    cache = os.path.join(os.environ.get("WORKSPACE_PATH", "/tmp"), "Amiri-Bold.ttf")
    if not (os.path.exists(cache) and os.path.getsize(cache) > 100000):
        import urllib.request
        urllib.request.urlretrieve(FONT_URL, cache)
    return cache


def calm_center(img, block_h):
    g = img.convert("L").resize((W // 6, H // 6))
    edges = np.asarray(g.filter(ImageFilter.FIND_EDGES), dtype=np.float32)
    bh = max(6, block_h // 6)
    best, best_y = 1e9, int(H * 0.5)
    lo, hi = int(H * 0.34 / 6), int(H * 0.68 / 6) - bh
    for y in range(lo, max(lo + 1, hi), 2):
        band = edges[y:y + bh, MARGIN // 6:(W - MARGIN) // 6]
        score = float(band.mean()) + 0.35 * float(band.max())
        if score < best:
            best, best_y = score, y * 6
    return best_y + block_h // 2


def text_overlay(img, txt, hook=False):
    draw = ImageDraw.Draw(img)
    font, size, lines = fit_text(draw, txt, HOOK_FONT if hook else BODY_FONT)
    line_h = int(size * 1.34)
    block_h = line_h * len(lines)
    cy = calm_center(img, block_h)

    box = (MARGIN, max(0, cy - block_h // 2), W - MARGIN, min(H, cy + block_h // 2))
    bg_lum = ImageStat.Stat(img.convert("L").crop(box)).mean[0]
    alpha0 = 150 if bg_lum < 60 else (180 if bg_lum < 95 else 210)

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    top, bot = cy - block_h // 2 - 150, cy + block_h // 2 + 150
    grad = Image.new("L", (1, H), 0)
    for y in range(H):
        if y < top or y > bot:
            v = 0
        elif y < cy:
            v = int(alpha0 * (y - top) / max(1, cy - top))
        else:
            v = int(alpha0 * (bot - y) / max(1, bot - cy))
        grad.putpixel((0, y), max(0, min(255, v)))
    scrim = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    scrim.putalpha(grad.resize((W, H)).filter(ImageFilter.GaussianBlur(28)))
    layer.alpha_composite(scrim)

    d = ImageDraw.Draw(layer)
    y0 = cy - block_h // 2 + line_h // 2
    for k, line in enumerate(lines):
        bb = d.textbbox((0, 0), line, font=font, direction="rtl", anchor="la")
        x = (W - (bb[2] - bb[0])) // 2 - bb[0]
        y = y0 + k * line_h - bb[1]
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(glow).text((x, y), line, font=font, fill=(0, 0, 0, 200),
                                  direction="rtl", anchor="la")
        layer.alpha_composite(glow.filter(ImageFilter.GaussianBlur(10)))
        d.text((x, y), line, font=font, fill=TEXT_RGB + (255,), direction="rtl", anchor="la")
    return layer


# ---------------------------------------------------------------- script
def sentences(script):
    raw = re.sub(r"\s+", " ", (script or "").strip())
    parts = [p.strip(" .،,") for p in re.split(r"[.؟!؟\n]+", raw) if p.strip(" .،,")]
    return parts or [script or ""]


MAX_WORDS = 9   # ~4s كلام بالمصري بإيقاع هادي


def _cut_long(part, max_words=MAX_WORDS):
    words = part.split()
    if len(words) <= max_words:
        return [part]
    cut = None
    for j in range(min(len(words) - 3, max_words), 2, -1):
        if words[j] in ("و", "لكن", "بس", "علشان", "عشان"):
            cut = j
            break
    if cut is None:
        cut = max(3, min(max_words, len(words) // 2))
    left = " ".join(words[:cut]).strip(" و")
    right = " ".join(words[cut:]).strip()
    if len(left.split()) < 2 or len(right.split()) < 2:
        return [part]
    return [left] + _cut_long(right, max_words)


def split_script(script, n=None):
    """سطر لكل مشهد: جمل طبيعية، مقطوعة بحيث كل سطر يتقال في ٣.٥-٤.٥ ثانية."""
    parts = []
    for s in sentences(script):
        parts.extend(_cut_long(s))
    limit = MAX_SCENES if n is None else min(n, MAX_SCENES_HARD)
    while len(parts) > limit:                  # لمّ أقصر جملتين مع بعض
        i = min(range(len(parts) - 1), key=lambda k: len(parts[k]) + len(parts[k + 1]))
        parts[i:i + 2] = [parts[i] + " " + parts[i + 1]]
    while len(parts) < 3 and len(parts) < len(sentences(script)):
        break
    return [p[:110] for p in parts]


# ---------------------------------------------------------------- render
def render_still(clip, ss, dur, txt, hook, work):
    """فريم مرجعي + طبقة النص — البوابة بتقيس عليهم، والفيديو بيتعمل في تمريرة واحدة."""
    tag = "%s_%.2f_%d" % (os.path.basename(clip).replace(".mp4", ""), ss, int(dur * 100))
    raw = os.path.join(work, "raw_%s.png" % tag)
    run = _run([ffmpeg_exe(), "-v", "error", "-y", "-ss", str(ss + dur / 2), "-i", clip,
                "-frames:v", "1", "-vf",
                "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d" % (W, H, W, H), raw])
    if run.returncode != 0 or not os.path.exists(raw):
        raise RuntimeError("قراءة اللقطة فشلت: " + run.stderr[-300:])
    frame = Image.open(raw).convert("RGB")
    layer = text_overlay(frame, txt, hook)
    _d0 = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    _font, _size, _tlines = fit_text(_d0, txt, HOOK_FONT if hook else BODY_FONT)
    meta = {"size": _size, "n_lines": len(_tlines),
            "widow": len(_tlines) > 1 and len(_tlines[-1].split()) < 2}
    png = os.path.join(work, "txt_%s.png" % tag)
    layer.save(png)
    comp = Image.alpha_composite(frame.convert("RGBA"), layer)
    cmp_path = os.path.join(work, "cmp_%s.png" % tag)
    comp.convert("RGB").save(cmp_path)
    del comp, layer, frame
    gc.collect()
    return cmp_path, raw, png, meta


def scene_plan(target=None, fast=False):
    """عدد المشاهد المناسب للمدة المطلوبة (٣ث للمونتاج العالي، ٤ث للعادي)."""
    if not target:
        return MAX_SCENES
    per = 3.0 if fast else 4.0
    try:
        want = int(round(float(target) / per))
    except (TypeError, ValueError):
        return MAX_SCENES
    return max(3, min(MAX_SCENES_HARD, want))


def build(script, topic, catalog, work, voice_lines=None, log=print, avoid=None,
          target=None, fast=False, cancel=None):
    """يبني الفيديو في تمريرة ffmpeg واحدة (إنكوder واحد بدل ستة) ويرجّع (mp4, scenes).

    كل مشهد: قص + سكيل + Ken Burns + جرّيد + overlay النص، وبعدين concat لكل المشاهد
    + فينييت + حبيبات، في نفس الأمر — أسرع بكتير على CPU ضعيف.
    """
    os.makedirs(work, exist_ok=True)
    tags = tags_for(topic, script)
    # المونتاج العالي: مشاهد أقصر (٢.٨-٣.٢ث) وعدد مشاهد على قد المدة المطلوبة
    scene_min, scene_max = (2.8, 3.2) if fast else (SCENE_MIN, SCENE_MAX)
    want = scene_plan(target, fast)
    lines = split_script(script, want)
    n_scenes = max(3, min(len(lines), want))
    log("خطة: %d مشهد × %.1f-%.1fث" % (n_scenes, scene_min, scene_max))

    durations = []
    for i in range(n_scenes):
        d = scene_min
        if voice_lines and i < len(voice_lines):
            d = max(scene_min, min(scene_max, round(voice_lines[i] + 0.55, 2)))
        durations.append(d)

    candidates = []
    for cand in pick_clips(catalog, tags, n_scenes, used=avoid):
        if cand["id"] in {c["id"] for c in candidates}:
            continue
        candidates.append(cand)
    if len(candidates) < n_scenes:
        raise RuntimeError("مفيش لقطات كفاية في الكتالوج (%d من %d)" % (len(candidates), n_scenes))

    scenes, idx = [], 0
    for i in range(n_scenes):
        if cancel is not None and cancel():
            raise RuntimeError("اتلغى: الجوب عدّى الوقت المسموح")
        chosen = None
        while idx < len(candidates):
            cand = candidates[idx]
            idx += 1
            local = os.path.join(work, "clip_%s.mp4" % cand["id"])
            prepped = os.path.join(PREP_DIR, "%s.mp4" % cand["id"])
            if os.path.exists(prepped):
                local = prepped
            try:
                if not os.path.exists(local):
                    download_clip(cand["url"], local)
                total = media_dur(local)
                if total < durations[i] + 0.6:
                    continue
                ss = min(1.0, max(0.0, (total - durations[i]) / 2))
                mkey = "%s|%.2f|%.2f" % (cand["id"], ss, durations[i])
                cached_m = metrics_get(mkey)
                if cached_m:
                    mv = cached_m["motion"]
                    lum = cached_m["lum"]
                else:
                    mv = motion_score(local, ss, durations[i])
                    lum = frame_lum(local, ss + durations[i] / 2)
                    if mv and lum:
                        metrics_put(mkey, mv, lum)
                if lum < 18 or lum > 120:
                    log("لقطة مرفوضة (سطوع %.1f): %s" % (lum, cand["id"]))
                    continue
                if mv < MIN_MOTION:
                    log("لقطة مرفوضة (حركة %.2f): %s" % (mv, cand["id"]))
                    continue
                chosen = (cand, local, ss, mv, lum)
                break
            except Exception as exc:  # noqa: BLE001
                log("لقطة فشلت: %s (%s)" % (cand["id"], exc))
        if not chosen:
            raise RuntimeError("مفيش لقطة مقبولة للمشهد %d" % (i + 1))
        cand, local, ss, mv, lum = chosen
        cmp_path, raw_path, layer_png, text_meta = render_still(local, ss, durations[i], lines[i],
                                                                i == 0, work)
        scenes.append({"i": i, "clip": cand["id"], "url": cand["url"], "start": ss,
                       "dur": durations[i], "motion": round(mv, 2), "text": lines[i],
                       "lum": round(lum, 1), "cmp": cmp_path, "raw": raw_path,
                       "min": scene_min, "max": scene_max, "text": text_meta,
                       "layer": layer_png, "prepped": local.startswith(PREP_DIR),
                       "src": local})
        log("مشهد %d: %s حركة %.2f مدة %.2f" % (i + 1, cand["id"], mv, durations[i]))

    grain = os.path.join(work, "grain.png")
    if not os.path.exists(grain):
        g = Image.effect_noise((W, H), 22).convert("L").point(lambda v: 128 + (v - 128) // 3)
        g.convert("RGB").save(grain)

    # كل مشهد بيتعمل في ffmpeg صغير لوحده (ذاكرة قليلة) وبعدين دمج بـ copy
    chunks = []
    for i, s_ in enumerate(scenes):
        if cancel is not None and cancel():
            raise RuntimeError("اتلغى: الجوب عدّى الوقت المسموح")
        out_i = os.path.join(work, "scene_%02d.mp4" % i)
        if s_.get("prepped"):
            fc_i = ("[0:v]fps=%d,scale=%d:%d,setsar=1[v];[v][1:v]overlay=0:0[o];"
                    "[o]vignette=PI/4.8[vg];"
                    "[vg][2:v]blend=all_mode=overlay:all_opacity=0.10,format=yuv420p[out]"
                    % (FPS, W, H))
        else:
            fc_i = (
                "[0:v]fps=%d,scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
                "zoompan=z='min(1.0+%.5f*on,%.2f)':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                ":s=%dx%d:fps=%d,scale=%d:%d,"
                "eq=contrast=1.07:brightness=-0.015:saturation=0.90:gamma=0.94,"
                "colorbalance=rs=.03:gs=.005:bs=-.03:rh=.05:gh=.015:bh=-.05,setsar=1[v];"
                "[v][1:v]overlay=0:0[o];[o]vignette=PI/4.8[vg];"
                "[vg][2:v]blend=all_mode=overlay:all_opacity=0.10,format=yuv420p[out]"
                % (FPS, RW, RH, RW, RH, 0.0016 if fast else 0.0006, 1.12 if fast else 1.04,
                   RW, RH, FPS, W, H))
        cmd = [ffmpeg_exe(), "-v", "error", "-y", "-threads", "1", "-filter_threads", "1",
               "-ss", str(s_["start"]), "-t", str(s_["dur"]),
               "-i", s_.get("src") or os.path.join(work, "clip_%s.mp4" % s_["clip"]),
               "-loop", "1", "-i", s_["layer"],
               "-loop", "1", "-i", grain,
               "-t", str(s_["dur"]), "-filter_complex", fc_i, "-map", "[out]", "-an",
               "-threads", "1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
               "-pix_fmt", "yuv420p", out_i]
        run = _run(cmd)
        if run.returncode != 0 or not os.path.exists(out_i):
            raise RuntimeError("تركيب المشهد %d فشل: %s" % (i + 1, run.stderr[-400:]))
        chunks.append(out_i)
        log("مشهد %d اتعمل (%d/%d)" % (i + 1, i + 1, len(scenes)))

    listing = os.path.join(work, "scenes.txt")
    with open(listing, "w", encoding="utf-8") as fh:
        for c in chunks:
            fh.write("file '%s'\n" % c)
    video = os.path.join(work, "video_only.mp4")
    run = _run([ffmpeg_exe(), "-v", "error", "-y", "-f", "concat", "-safe", "0",
                "-i", listing, "-c", "copy", "-movflags", "+faststart", video])
    if run.returncode != 0 or not os.path.exists(video):
        raise RuntimeError("دمج المشاهد فشل: " + run.stderr[-400:])
    return video, scenes


def mux(video, audio, out):
    run = _run([ffmpeg_exe(), "-v", "error", "-y", "-i", video, "-i", audio,
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
                "-movflags", "+faststart", out])
    if run.returncode != 0:
        raise RuntimeError("دمج الصوت فشل: " + run.stderr[-400:])
    return out


# ---------------------------------------------------------------- gate
def _text_mask(cmp_path, raw_path, scale=1.0):
    """قناع الحروف: بكسلات فاتحة في صورة النص، واتغيرت عن الخلفية الأصلية.

    كده السكرم المتدرّج مش بيتحسب نص، ومحتوى اللقطة الفاتح مش بيتحسب نص.
    """
    c_im = Image.open(cmp_path).convert("RGB")
    r_im = Image.open(raw_path).convert("RGB")
    if scale != 1.0:
        size = (int(c_im.width / scale), int(c_im.height / scale))
        c_im = c_im.resize(size)
        r_im = r_im.resize(size)
    cmp_arr = np.asarray(c_im, dtype=np.float32)
    raw_arr = np.asarray(r_im, dtype=np.float32)
    del c_im, r_im
    lum = 0.299 * cmp_arr[:, :, 0] + 0.587 * cmp_arr[:, :, 1] + 0.114 * cmp_arr[:, :, 2]
    raw_lum = 0.299 * raw_arr[:, :, 0] + 0.587 * raw_arr[:, :, 1] + 0.114 * raw_arr[:, :, 2]
    # الحروف أفتح بكتير من الخلفية؛ السكرم بيغمّق، فمش هيتحسب نص
    return (lum > 120) & ((lum - raw_lum) > 45)


def verify(mp4, scenes, work, log=print):
    """بوابة الجودة: قياس على البكسلات النهائية بعد الرندر."""
    problems, metrics = [], []
    total = sum(s["dur"] for s in scenes)
    vid_dur = media_dur(mp4)
    if abs(vid_dur - total) > 1.2:
        problems.append("مدة الفيديو %.2f مختلفة عن مجموع المشاهد %.2f" % (vid_dur, total))

    seen = {}
    for s in scenes:
        cid = s.get("clip")
        if cid in seen:
            problems.append("مشهد %d: نفس الكليب بتاع مشهد %d" % (s["i"] + 1, seen[cid] + 1))
        else:
            seen[cid] = s["i"]

    t = 0.0
    for s in scenes:
        mid = t + s["dur"] / 2
        frame = os.path.join(work, "gate_%d.png" % s["i"])
        _run([ffmpeg_exe(), "-v", "error", "-y", "-ss", str(mid), "-i", mp4,
              "-frames:v", "1", frame])
        scale = 3.0
        if os.path.exists(frame):
            im_small = Image.open(frame).convert("RGB")
            im_small = im_small.resize((int(im_small.width / scale), int(im_small.height / scale)))
            arr = np.asarray(im_small, dtype=np.float32)
            del im_small
        else:
            arr = None
        mask = (_text_mask(s["cmp"], s["raw"], scale)
                if s.get("cmp") and s.get("raw") and os.path.exists(s["cmp"]) and os.path.exists(s["raw"])
                else None)
        row = {"scene": s["i"], "dur": s["dur"], "motion": s["motion"]}
        if arr is None or mask is None or mask.sum() < 200:
            problems.append("مشهد %d: مفيش نص مقاس" % (s["i"] + 1))
        else:
            ys, xs = np.where(mask)
            x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
            row.update({"x0": x0, "x1": x1, "y_pct": round(y0 / H * 100, 1)})
            mx0, mx1 = x0 * scale, x1 * scale
            if mx0 < MARGIN - 2 or mx1 > W - MARGIN + 2:
                problems.append("مشهد %d: النص بره الهامش (%d..%d)" % (s["i"] + 1, int(mx0), int(mx1)))
            crop = arr[y0:y1 + 1, x0:x1 + 1]
            sub = mask[y0:y1 + 1, x0:x1 + 1]
            lum = 0.299 * crop[:, :, 0] + 0.587 * crop[:, :, 1] + 0.114 * crop[:, :, 2]
            bg_pixels = lum[~sub]
            if bg_pixels.size < 50:
                problems.append("مشهد %d: مفيش خلفية كفاية تحت النص" % (s["i"] + 1))
                bg = 0.0
            else:
                bg = float(np.percentile(bg_pixels, 30))
            ratio = contrast_against(bg)
            row.update({"bg_lum": round(bg, 1), "contrast": round(ratio, 2)})
            if ratio < MIN_CONTRAST:
                problems.append("مشهد %d: تباين %.2f أقل من %.1f" % (s["i"] + 1, ratio, MIN_CONTRAST))
        text_meta = s.get("text") or {}
        if text_meta.get("widow"):
            problems.append("مشهد %d: سطر يتيم (كلمة لوحدها في آخر سطر)" % (s["i"] + 1))
        if text_meta.get("size") and text_meta["size"] < MIN_FONT + 2:
            problems.append("مشهد %d: الخط صغير أوي (%d)" % (s["i"] + 1, int(text_meta["size"])))
        if s["motion"] < MIN_MOTION:
            problems.append("مشهد %d: حركة %.2f أقل من %.1f" % (s["i"] + 1, s["motion"], MIN_MOTION))
        if not (s.get("min", SCENE_MIN) - 0.01 <= s["dur"] <= s.get("max", SCENE_MAX) + 0.01):
            problems.append("مشهد %d: مدة %.2f بره المدى" % (s["i"] + 1, s["dur"]))
        metrics.append(row)
        t += s["dur"]
    if len(scenes) < 3:
        problems.append("عدد المشاهد أقل من ٣")
    for p in problems:
        log("بوابة: " + p)
    return (not problems), problems, metrics
