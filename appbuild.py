"""appbuild — مولّد التطبيقات والمواقع: HTML واحد بيفتح ويشتغل، ورابط عام من نفس السيرفر.

مفيش مكتبات خارجية ومفيش CDN: الملف اللي بيتولّد بيشتغل أوفلاين، RTL، وحفظ محلي.
الستور: Turso KeyValue بنفس طريقة الموقع (`builtapp:<slug>`).

الاستخدام من app.py:  import appbuild   (سطر واحد — بيسجّل الـroutes لوحده)
الاستخدام من البوت:   await appbuild.flow_go(bot, chat_id, uid, intent, values, gate)
"""
from __future__ import annotations

import asyncio
import html as _html
import logging
import json
import os
import re
import secrets
import time

logger = logging.getLogger("appbuild")

KV_PREFIX = "builtapp:"
SLUG_RE = re.compile(r"^[a-z0-9]{6,16}$")
FALLBACK_BASE = "https://ai-bot-xxif.onrender.com"


def base_url() -> str:
    return (os.environ.get("PUBLIC_URL") or FALLBACK_BASE).rstrip("/")


def new_slug() -> str:
    return secrets.token_hex(5)


# ------------------------------------------------------------------ storage
async def publish(slug: str, html_text: str, meta: dict) -> bool:
    """من جوه البوت (نفس الـloop) — كتابة مباشرة على KeyValue."""
    try:
        import ai_bot  # noqa: PLC0415  (الوحدة اللي app.py حمّلها)
        payload = json.dumps({"html": html_text, "meta": meta,
                              "at": int(time.time())}, ensure_ascii=False)
        await ai_bot.KeyValue.put(KV_PREFIX + slug, payload)
        return True
    except Exception:  # noqa: BLE001
        return False


KV_DOWN = {"kv_down": True}


def fetch(slug: str) -> dict | None:
    """من جوه Flask (thread تاني) — عبر نفس جسر site_pages.

    لو الستور مش جاهز (أول ثواني بعد أي ريستارت) بيعيد المحاولة، ولو لسه
    فاشل بيرجع KV_DOWN عشان الصفحة ترد 503 «جرّب بعد ثانية» بدل 404 كذب.
    """
    if not SLUG_RE.match(slug or ""):
        return None
    last_err = None
    for attempt in range(3):
        try:
            import site_pages  # noqa: PLC0415
            data = site_pages._kv_get(KV_PREFIX + slug)
            if isinstance(data, dict) and data.get("html"):
                return data
            if data is not None:
                return None  # الستور رد فعلًا: مفيش صفحة بالـslug ده
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.4 * (attempt + 1))
    if last_err is not None:
        return KV_DOWN
    return None


# ------------------------------------------------------------------- routes
MISSING_PAGE = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>الرابط مش موجود</title>
<body style="font-family:system-ui,Segoe UI,Tahoma,sans-serif;background:#0b1020;color:#eef;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center">
<div><h2 style="margin:0 0 8px">الرابط ده مش متاح</h2>
<p style="opacity:.7;margin:0">لو التطبيق بتاعك، ابعت للبوت «افتح تطبيقي» وهو هيبعتلك رابط جديد.</p></div>
</body></html>"""

WARMING_PAGE = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="3">
<title>ثانية واحدة</title>
<body style="font-family:system-ui,Segoe UI,Tahoma,sans-serif;background:#0b1020;color:#eef;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center">
<div><h2 style="margin:0 0 8px">بجهزه، ثانية واحدة</h2>
<p style="opacity:.7;margin:0">الصفحة موجودة — بفتحها حالًا.</p></div>
</body></html>"""


try:  # مولّد الملفات: PDF / Word / Excel / PowerPoint
    import files_make as _fm  # noqa: PLC0415
except Exception:  # noqa: BLE001
    _fm = None

_FILES_DIR = os.environ.get("ZK_FILES_DIR") or "/tmp/zk_files"


def file_spec_from_topic(topic: str, fmt: str) -> dict:
    """مواصفات ملف من وصف واحد: عنوان + أقسام + جداول/سلايدات."""
    spec = make_spec("doc", {"lang": "ar"}, topic, "ar")
    cl = [c for c in _clauses(topic) if len(c) > 3] or [topic]
    title = cl[0]
    sub = cl[1] if len(cl) > 1 else ""
    body = [c for c in cl[2:]] or cl[1:]
    out = {"title": title[:70], "sub": sub[:120]}
    if fmt in ("pdf", "docx"):
        out["sections"] = [("الملخص", [b for b in body[:3]] or ["—"]),
                           ("التفاصيل", body[:4] or ["—"])]
    elif fmt == "xlsx":
        rows = [[b[:40], _ar_num(i + 1), ""] for i, b in enumerate(body[:6])]
        out = {"title": title[:40], "headers": ["البند", "العدد", "ملاحظة"], "rows": rows}
    else:
        slides = [(title[:50], sub or topic[:80])]
        for b in body[:4]:
            slides.append((b[:40], ""))
        out = {"title": title[:50], "slides": slides}
    return out


def _save_file(data: bytes, name: str) -> str:
    os.makedirs(_FILES_DIR, exist_ok=True)
    fid = "%08x" % (int(time.time() * 1000) & 0xFFFFFFFF)
    path = os.path.join(_FILES_DIR, fid)
    with open(path, "wb") as fh:
        fh.write(data)
    with open(path + ".name", "w", encoding="utf-8") as fh:
        fh.write(name)
    return fid


async def flow_file(bot, chat_id: int, uid: int, values: dict, gate=None) -> bool:
    """ملف من وصف: PDF / Word / Excel / PowerPoint — بيوصل كملف جوه الشات."""
    values = dict(values or {})
    topic = (values.get("topic") or "").strip()
    fmt = (values.get("fmt") or "pdf").lower()
    if fmt not in ("pdf", "docx", "xlsx", "pptx"):
        fmt = "pdf"
    if gate is not None:
        try:
            if not await gate(bot, chat_id, uid, "file", "ar"):
                return True
        except Exception:  # noqa: BLE001
            pass
    if _fm is None:
        return True
    data, name = _fm.make(fmt, file_spec_from_topic(topic, fmt))
    try:
        import io  # noqa: PLC0415
        from telebot.types import InputFile  # noqa: PLC0415
        await bot.send_document(chat_id, InputFile(io.BytesIO(data), name),
                                visible_file_name=name,
                                caption="ملفك جاهز — %s" % name.rsplit(".", 1)[0][:60])
    except Exception:  # noqa: BLE001
        pass
    return True


def register(app) -> None:
    from flask import Response, jsonify, request  # noqa: PLC0415

    if getattr(app, "_appbuild_done", False):
        return
    app._appbuild_done = True

    @app.route("/a/<slug>", methods=["GET"])
    def _appbuild_view(slug):
        rec = fetch(slug)
        if rec is KV_DOWN:
            return Response(WARMING_PAGE, status=503, mimetype="text/html",
                            headers={"Retry-After": "3"})
        if not rec:
            return Response(MISSING_PAGE, status=404, mimetype="text/html")
        resp = Response(rec["html"], mimetype="text/html")
        resp.headers["Cache-Control"] = "public, max-age=300"
        resp.headers["X-Robots-Tag"] = "noindex"
        return resp

    @app.route("/a/<slug>/img/<name>.png", methods=["GET"])
    def _appbuild_img(slug, name):
        from flask import send_file  # noqa: PLC0415
        path = site_image(slug, name)
        if not path:
            return jsonify(ok=False), 404
        return send_file(path, mimetype="image/jpeg", max_age=86400)

    @app.route("/a/<slug>/preview.png", methods=["GET"])
    def _appbuild_preview(slug):
        from flask import send_file  # noqa: PLC0415
        path = preview_png(slug)
        if not path:
            return jsonify(ok=False, error="مفيش حاجة بالرابط ده"), 404
        return send_file(path, mimetype="image/png", max_age=60)

    @app.route("/a/<slug>/edit", methods=["POST"])
    def _appbuild_edit(slug):
        """تعديل على نفس اللينك: HTML الحالي + الطلب → HTML معدّل → publish → فحص 200."""
        rec = fetch(slug)
        if rec is KV_DOWN:
            return jsonify(ok=False, error="لسه بجهز، جرّب بعد ثانية"), 503
        if not rec:
            return jsonify(ok=False, error="مفيش حاجة بالرابط ده"), 404
        data = request.get_json(force=True, silent=True) or {}
        ask = str(data.get("request") or "").strip()[:400]
        if not ask:
            return jsonify(ok=False, error="اكتب التعديل المطلوب"), 400
        prompt = ("ده كود صفحة HTML شغالة. عدّلها حسب الطلب، وارجع HTML كامل بس "
                  "من غير أي شرح ومن غير ```:\n\nالطلب: %s\n\nالكود:\n%s"
                  % (ask, rec["html"][:12000]))
        html_new = _quick_edit(rec.get("html") or "", ask)
        if not html_new:
            out = (_model_sync(prompt, timeout=70, cap=2600) or "").strip()
            a, b = out.find("<!doctype"), out.rfind("</html>")
            if a < 0 or b <= a:
                a, b = out.find("<html"), out.rfind("</html>")
            if a < 0 or b <= a:
                # الموديل ساعات يرجّع من نص الـhead أو من الـbody — بنلمّ اللي رجع كله
                for _tag in ("<head", "<meta", "<body", "<div", "<section"):
                    a = out.find(_tag)
                    if a >= 0:
                        break
                b = out.rfind("</html>")
                if b <= a:
                    b = len(out) - 1
            if a < 0:
                try:
                    import app as _app  # noqa: PLC0415
                    _app.log("edit model unusable: %r" % out[:120])
                except Exception:  # noqa: BLE001
                    pass
                return jsonify(ok=False, error="مش عارف أعدّل الطلب ده — جرّب صيغة أوضح"), 502
            html_new = out[a:b + 7]
            if "</html>" not in html_new:
                if "<body" not in html_new:
                    html_new = "<html dir=\"rtl\"><body>" + html_new + "</body></html>"
                else:
                    html_new = "<html dir=\"rtl\">" + html_new + "</html>"
        # حماية: ممنوع نستبدل صفحة كاملة بجزء أصغر — الصفحة الشغالة تفضل زي ما هي
        _old_len = len(rec.get("html") or "")
        _new_len = len(html_new or "")
        if (not html_new or _new_len < max(1200, int(_old_len * 0.55))
                or not re.search(r"<h[12][\s>]", html_new)):
            _note("edit rejected: shrank %d -> %d" % (_old_len, _new_len))
            return jsonify(ok=False, error="مش عارف أعدّل الطلب ده — جرّب صيغة أوضح"), 502
        meta = dict(rec.get("meta") or {})
        meta["at"] = int(time.time())
        meta["edited"] = True
        if not _store_sync(slug, html_new, meta):
            return jsonify(ok=False, error="الحفظ فشل"), 500
        back = fetch(slug)
        ok = bool(back) and back is not KV_DOWN and back.get("html") == html_new
        return jsonify(ok=ok, slug=slug, url="/a/" + slug, bytes=len(html_new)), (200 if ok else 502)

    @app.route("/builder", methods=["GET"])
    def _studio_page():
        return Response(studio_page(), mimetype="text/html")

    @app.route("/builder/build", methods=["POST"])
    def _studio_build():
        data = request.get_json(force=True, silent=True) or {}
        topic = str(data.get("topic") or "").strip()[:400]
        raw_intent = str(data.get("intent") or "").strip()
        if raw_intent in ("app", "website", "doc", "video"):
            intent = raw_intent
        else:
            intent = guess_intent(topic) or "website"
            _note("studio intent inferred: %s (%r)" % (intent, topic[:60]))
        # نوع النشاط يغلب: «تطبيق لمطعم» = موقع مطعم، و«موقع حجز» = تطبيق حجز
        if intent in ("app", "website"):
            _g = guess_intent(topic)
            if _g and _g != intent:
                _note("studio intent corrected: %s -> %s (%r)" % (intent, _g, topic[:60]))
                intent = _g
        values = data.get("values") or {}
        if not topic:
            return jsonify(ok=False, error="اكتب الطلب الأول")
        if intent == "video":
            job_id = _video_job_start(topic, values)
            return jsonify(ok=True, job=job_id)
        spec = make_spec(intent, values, topic, "ar")
        if intent == "doc":
            spec = fill_doc(spec)
        else:
            # محتوى حقيقي من الموديل — من غيره الموقع بيطلع قالب فاضي
            try:
                import asyncio as _aio  # noqa: PLC0415
                import app as _app  # noqa: PLC0415
                _loop = (_app._holder or {}).get("loop")
                if _loop is not None:
                    spec = _aio.run_coroutine_threadsafe(enrich(spec), _loop).result(timeout=40)
            except Exception as exc:  # noqa: BLE001
                _note("studio enrich failed: %s: %s" % (type(exc).__name__, str(exc)[:140]))
        # وصف الصورة بالإنجليزي: من الموديل، ولو مجاش نطلبه لوحده (مفيش صورة عامة غلط)
        try:
            if not str((spec.get("content") or {}).get("img") or "").strip():
                _topic = (spec.get("topic") or spec.get("title") or "").strip()
                if _topic:
                    _en = _model_sync(
                        "Translate this business into a SHORT English photo prompt "
                        "(place + product, max 12 words, no people). Reply with the prompt only.\n"
                        + _topic, timeout=25)
                    _en = " ".join((_en or "").split())[:140]
                    if 8 <= len(_en) <= 140 and "http" not in _en:
                        spec.setdefault("content", {})["img"] = _en
                        _note("studio img prompt from model: %r" % _en)
        except Exception as _exc:  # noqa: BLE001
            _note("studio img prompt failed: %s" % type(_exc).__name__)
        html_text, meta = build(spec)
        # فحص جودة: لو المخرج ضعيف (مفيش أسعار/عنوان عام/صورة واحدة) محاولة تانية
        _issues = quality_issues(spec, html_text)
        if _issues:
            _note("studio quality attempt1: %s" % ",".join(_issues))
            try:
                import asyncio as _aio2  # noqa: PLC0415
                import app as _app2  # noqa: PLC0415
                _loop2 = (_app2._holder or {}).get("loop")
                if _loop2 is not None:
                    _spec2 = dict(spec)
                    _spec2.pop("content", None)
                    _hint = "عناصر items بأسعار حقيقية من الوصف، عنوان why يخص النشاط، وimg إنجليزي قصير"
                    _spec2 = _aio2.run_coroutine_threadsafe(
                        enrich(_spec2, hint=_hint), _loop2).result(timeout=40)
                    _html2, _meta2 = build(_spec2)
                    if len(quality_issues(_spec2, _html2)) < len(_issues):
                        spec, html_text, meta = _spec2, _html2, _meta2
                        _issues = quality_issues(spec, html_text)
                        _note("studio quality attempt2: %s" % (",".join(_issues) or "ok"))
            except Exception as _exc:  # noqa: BLE001
                _note("studio retry failed: %s" % type(_exc).__name__)

        # الحفظ لازم ينجح ويتأكد قبل أي وعد بلينك: مفيش url لو الصفحة مش متخزنة
        stored = False
        for _try in range(3):
            stored = _store_sync(spec["slug"], html_text, meta)
            if stored and fetch(spec["slug"]):
                break
            time.sleep(0.4 * (_try + 1))
        if not stored or not fetch(spec["slug"]):
            _note("build: store failed for %s" % spec["slug"])
            return jsonify(ok=False, slug=spec["slug"],
                           error="مش قادر أحفظ الصفحة دلوقتي"), 503
        try:  # صورة الهيرو تتولّد مع البناء عشان الصفحة تفتح بسرعة
            if str((spec.get("content") or {}).get("img") or "").strip():
                site_image(spec["slug"], "hero")
        except Exception:  # noqa: BLE001
            pass
        _ask = ""
        if "generic_app" in _issues:
            _ask = "إيه نوع النشاط؟ (مطعم/كافيه/محل/عيادة/حجز) — أكتبه وأنا أبني الشكل الصح"
        return jsonify(ok=True, url="/a/" + spec["slug"], slug=spec["slug"],
                       title=spec["title"], quality=_issues, ask=_ask)

    @app.route("/a/<slug>/rows", methods=["GET", "POST"])
    def _appbuild_rows(slug):
        """بيانات التطبيق على السيرفر: نفس الحجوزات من أي جهاز + منع تعارض المواعيد."""
        if not SLUG_RE.match(slug or ""):
            return jsonify(ok=False), 404
        import site_pages  # noqa: PLC0415
        key = "approws:" + slug
        data = site_pages._kv_get(key) or {}
        rows = data.get("rows") if isinstance(data.get("rows"), list) else []

        def _slot(r):
            d = str((r or {}).get("date") or "").strip()
            t = str((r or {}).get("time") or "").strip()
            return (d + " " + t) if (d and t) else ""

        if request.method == "GET":
            return jsonify(ok=True, rows=rows, count=len(rows))
        body = request.get_json(force=True, silent=True) or {}
        add = body.get("add")
        if isinstance(add, dict):
            slot = _slot(add)
            if slot and any(_slot(r) == slot for r in rows):
                return jsonify(ok=False, error="الموعد ده محجوز — اختار وقت تاني",
                               rows=rows), 409
            add = dict(add)
            add.setdefault("id", secrets.token_hex(6))
            add["at"] = int(time.time() * 1000)
            rows = (rows + [add])[-800:]
        elif isinstance(body.get("rows"), list):
            new = [r for r in body["rows"] if isinstance(r, dict)][-800:]
            seen = set()
            for r in new:
                slot = _slot(r)
                if not slot:
                    continue
                if slot in seen:
                    return jsonify(ok=False, error="الموعد ده محجوز — اختار وقت تاني",
                                   rows=rows), 409
                seen.add(slot)
            rows = new
        else:
            return jsonify(ok=False, error="bad request"), 400
        ok = site_pages._kv_put(key, {"rows": rows, "at": int(time.time())})
        if not ok:
            return jsonify(ok=False, error="مش قادر أحفظ دلوقتي", rows=rows), 503
        return jsonify(ok=True, rows=rows, count=len(rows))

    @app.route("/a/<slug>/zip", methods=["GET"])
    def _appbuild_zip(slug):
        rec = fetch(slug)
        if not rec:
            return jsonify(ok=False, error="not found"), 404
        import io as _io  # noqa: PLC0415
        import zipfile  # noqa: PLC0415
        from flask import send_file  # noqa: PLC0415
        meta = rec.get("meta") or {}
        title = meta.get("title") or slug
        html_text = rec.get("html") or ""
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("index.html", html_text)
            z.writestr("manifest.json", json.dumps({
                "name": title, "short_name": title[:12], "start_url": "./index.html",
                "display": "standalone", "background_color": "#ffffff",
                "theme_color": "#6B2A6B", "dir": "rtl", "lang": "ar",
                "icons": [{"src": "icon.svg", "sizes": "any", "type": "image/svg+xml"}]},
                ensure_ascii=False, indent=2))
            letter = (title.strip()[:1] or "Z")
            z.writestr("icon.svg", (
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
                '<rect width="512" height="512" rx="96" fill="#6B2A6B"/>'
                '<text x="256" y="340" font-size="260" text-anchor="middle" fill="#fff" '
                'font-family="Tahoma,Arial">%s</text></svg>') % letter)
            z.writestr("README.txt", (
                "%s\n\nالملفات:\n  index.html  — التطبيق كامل، يشتغل من غير إنترنت\n"
                "  manifest.json — إعدادات التثبيت على الموبايل (PWA)\n  icon.svg — الأيقونة\n\n"
                "طريقة التشغيل:\n  1) فك الضغط.\n  2) افتح index.html بأي متصفح.\n"
                "  3) للرفع على استضافة: ارفع محتويات الفولدر كما هي.\n\n"
                "البيانات بتتحفظ على جهاز المستخدم (localStorage) ومفيش سيرفر مطلوب.\n"
                % title))
            z.writestr("start.sh", "#!/usr/bin/env sh\ncd \"$(dirname \"$0\")\" && python3 -m http.server 8080\n")
        buf.seek(0)
        return send_file(buf, mimetype="application/zip", as_attachment=True,
                         download_name="%s.zip" % (meta.get("file_name") or slug).replace(".html", ""))

    @app.route("/f/<fid>", methods=["GET"])
    def _files_serve(fid):
        from flask import send_from_directory  # noqa: PLC0415
        name = ""
        try:
            with open(os.path.join(_FILES_DIR, fid + ".name"), encoding="utf-8") as fh:
                name = fh.read().strip() or fid
        except Exception:  # noqa: BLE001
            name = fid
        return send_from_directory(_FILES_DIR, fid, as_attachment=True, download_name=name)

    @app.route("/builder/file", methods=["POST"])
    def _studio_file():
        data = request.get_json(force=True, silent=True) or {}
        topic = str(data.get("topic") or "").strip()[:400]
        fmt = str(data.get("fmt") or "pdf").lower()
        if fmt not in ("pdf", "docx", "xlsx", "pptx"):
            fmt = "pdf"
        if not topic or _fm is None:
            return jsonify(ok=False, error="اكتب الطلب الأول")
        try:
            payload, name = _fm.make(fmt, file_spec_from_topic(topic, fmt))
            fid = _save_file(payload, name)
            return jsonify(ok=True, url="/f/" + fid, title=name, fmt=fmt)
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error=type(exc).__name__)

    @app.route("/builder/job/<job_id>", methods=["GET"])
    def _studio_job(job_id):
        job = _VIDEO_JOBS.get(job_id) or {}
        if not job:
            return jsonify(ok=False, state="error")
        return jsonify(ok=True, state=job.get("state") or "running",
                       url=job.get("url") or "", title=job.get("title") or "",
                       seconds=job.get("seconds") or 0, note=job.get("note") or "")

    @app.route("/a/<slug>/download", methods=["GET"])
    def _appbuild_download(slug):
        rec = fetch(slug)
        if not rec:
            return Response(MISSING_PAGE, status=404, mimetype="text/html")
        name = (rec.get("meta") or {}).get("file_name") or (slug + ".html")
        resp = Response(rec["html"], mimetype="text/html")
        resp.headers["Content-Disposition"] = 'attachment; filename="%s"' % name
        return resp



# --------------------------------------------------------------- /studio
STUDIO_CSS = """
*{box-sizing:border-box}body{margin:0;background:#0b1020;color:#eef2ff;
font-family:system-ui,-apple-system,"Segoe UI",Tahoma,Arial,sans-serif;line-height:1.6}
.wrap{max-width:900px;margin:0 auto;padding:22px}
h1{font-size:24px;margin:0 0 4px}p.lead{color:#9aa6c4;margin:0 0 18px;font-size:14px}
.card{background:#141b2e;border:1px solid #222d47;border-radius:16px;padding:16px;margin-bottom:14px}
.seg{display:flex;gap:8px;margin-bottom:14px}
.seg button{flex:1;background:#141b2e;border:1px solid #2a3550;color:#cfd8ee;padding:12px;
border-radius:12px;font:inherit;font-weight:700;cursor:pointer}
.seg button.on{background:#5b5bd6;border-color:#5b5bd6;color:#fff}
label{display:block;font-size:13px;font-weight:700;margin:12px 0 6px;color:#cfd8ee}
textarea,input,select{width:100%;padding:12px;border-radius:12px;background:#0e1526;color:#eef2ff;
border:1px solid #2a3550;font:inherit}
textarea{min-height:96px;resize:vertical}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.go{width:100%;margin-top:16px;padding:14px;border:0;border-radius:14px;background:#5b5bd6;color:#fff;
font:inherit;font-weight:800;font-size:16px;cursor:pointer}
.go[disabled]{opacity:.6}
.out{display:none;margin-top:14px}
.out.on{display:block}
iframe{width:100%;height:520px;border:1px solid #2a3550;border-radius:14px;background:#fff}
.links{display:flex;gap:10px;margin-top:10px;flex-wrap:wrap}
.links a{flex:1;text-align:center;padding:12px;border-radius:12px;background:#1c2740;color:#dbe4ff;
text-decoration:none;font-weight:700;font-size:14px;border:1px solid #2a3550}
.note{font-size:12px;color:#8b97b5;margin-top:10px}
"""

STUDIO_JS = r"""
var intent='app';
function pick(v){intent=v;
 document.querySelectorAll('.seg button').forEach(function(b){b.classList.toggle('on',b.dataset.v===v)});
 document.getElementById('appOpts').style.display=(v==='app')?'block':'none';
 document.getElementById('siteOpts').style.display=(v==='website')?'block':'none';
 document.getElementById('videoOpts').style.display=(v==='video')?'block':'none';
 document.getElementById('docHint').style.display=(v==='doc')?'block':'none';
 var fo=document.getElementById('fileOpts');if(fo)fo.style.display=(v==='file')?'block':'none'}
function val(id){var e=document.getElementById(id);return e?e.value:''}
function build(){
 var t=val('topic').trim();
 if(!t){document.getElementById('topic').focus();return}
 var btn=document.getElementById('go');btn.disabled=true;btn.textContent='بيبني…';
 document.getElementById('err').textContent='';
 if(intent==='file'){
  fetch('/builder/file',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({topic:t,fmt:val('fmt')})})
  .then(function(r){return r.json()}).then(function(d){
    btn.disabled=false;btn.textContent='ابنِ';
    if(!d.ok){document.getElementById('err').textContent='حصلت مشكلة — جرّب تاني.';return}
    var out=document.getElementById('out');out.classList.add('on');
    document.getElementById('frame').src='';
    document.getElementById('open').href=d.url;
    document.getElementById('dl').href=d.url;
    document.getElementById('title').textContent=d.title||'';
    document.getElementById('err').textContent='الملف جاهز — اضغط تنزيل.';
    out.scrollIntoView({behavior:'smooth'})});
  return}
 var body={intent:intent,topic:t,values:{lang:val('lang'),colors:val('colors'),
   screens:val('screens'),pages:val('pages'),login:val('login'),pay:val('pay'),
   audience:val('audience'),kind:val('kind'),duration:val('duration'),voice:val('voice')}};
 fetch('/builder/build',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
 .then(function(r){return r.json()}).then(function(d){
   if(!d.ok){btn.disabled=false;btn.textContent='ابنِ';document.getElementById('err').textContent='حصلت مشكلة — جرّب تاني.';return}
   if(d.job){waitJob(d.job,btn);return}
   show(d);btn.disabled=false;btn.textContent='ابنِ';
 }).catch(function(){btn.disabled=false;btn.textContent='ابنِ';
   document.getElementById('err').textContent='حصلت مشكلة — جرّب تاني.'})}
function waitJob(id,btn){
 document.getElementById('err').textContent='الفيديو بيتعمل دلوقتي — الصفحة بتحدّث لوحدها.';
 var tick=setInterval(function(){
  fetch('/builder/job/'+id).then(function(r){return r.json()}).then(function(d){
   if(d.state==='done'){clearInterval(tick);document.getElementById('err').textContent='';
     show(d);btn.disabled=false;btn.textContent='ابنِ'}
   else if(d.state==='error'){clearInterval(tick);document.getElementById('err').textContent='حصلت مشكلة — جرّب تاني.';
     btn.disabled=false;btn.textContent='ابنِ'}
  })},4000)}
function show(d){
 var out=document.getElementById('out');out.classList.add('on');
 document.getElementById('frame').src=d.url+'?v='+Date.now();
 document.getElementById('open').href=d.url;
 document.getElementById('dl').href=d.url+'/download';
 document.getElementById('title').textContent=d.title||'';
 out.scrollIntoView({behavior:'smooth'})}
"""

STUDIO_HTML = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>استوديو ذكية</title><style>__CSS__</style></head><body><div class="wrap">
<h1>استوديو ذكية</h1><p class="lead">اكتب الطلب، اختار الشكل، واضغط ابنِ — بيطلع تطبيق أو موقع شغّال على رابط.</p>
<div class="card">
<div class="seg"><button class="on" data-v="app" onclick="pick('app')">تطبيق</button>
<button data-v="website" onclick="pick('website')">موقع</button>
<button data-v="video" onclick="pick('video')">فيديو</button>
<button data-v="doc" onclick="pick('doc')">مستند</button>
<button data-v="file" onclick="pick('file')">ملف</button></div>
<label>عايز إيه بالظبط؟</label>
<textarea id="topic" placeholder="مثال: تطبيق مهام لمتابعة شغلي اليومي — شاشات، أولويات، ومواعيد"></textarea>
<div id="appOpts">
<div class="grid">
<div><label>الشاشات</label><select id="screens"><option value="3">3 شاشات</option><option value="5" selected>5 شاشات</option><option value="7">7 أو أكتر</option></select></div>
<div><label>مين هيستخدمه</label><select id="audience"><option value="public">الجمهور العام</option><option value="team">أنا وفريقي</option><option value="customers">عملاء</option></select></div>
<div><label>تسجيل دخول</label><select id="login"><option value="no">لأ</option><option value="yes">أيوه</option></select></div>
<div><label>دفع</label><select id="pay"><option value="no">لأ</option><option value="yes">أيوه</option></select></div>
</div></div>
<div id="siteOpts" style="display:none">
<div class="grid">
<div><label>نوع الموقع</label><select id="kind"><option value="landing">تعريفي</option><option value="shop">متجر</option><option value="blog">مدونة</option></select></div>
<div><label>الصفحات</label><select id="pages"><option value="1">صفحة واحدة</option><option value="3" selected>3 صفحات</option><option value="5">5 صفحات</option></select></div>
<div><label>دفع</label><select id="pay2" onchange="document.getElementById('pay').value=this.value"><option value="no">لأ</option><option value="yes">أيوه</option></select></div>
<div><label>مين هيستخدمه</label><select id="audience2" onchange="document.getElementById('audience').value=this.value"><option value="customers">عملاء</option><option value="public">الجمهور العام</option></select></div>
</div></div>
<div id="videoOpts" style="display:none">
<div class="grid">
<div><label>مدة الفيديو</label><select id="duration">
<option value="10">١٠ ثواني</option><option value="30" selected>٣٠ ثانية</option>
<option value="60">دقيقة</option></select></div>
<div><label>الصوت</label><select id="voice">
<option value="egyptian" selected>مصري</option><option value="arabic">عربي فصحى</option>
<option value="foreign">أجنبي</option></select></div>
</div></div>
<div id="fileOpts" style="display:none">
<div class="grid"><div><label>نوع الملف</label><select id="fmt">
<option value="pdf" selected>PDF</option><option value="docx">Word</option>
<option value="xlsx">Excel</option><option value="pptx">PowerPoint</option></select></div></div></div>
<div id="docHint" style="display:none"><p class="note">مستند مرتب جاهز للقراءة والطباعة والتنزيل.</p></div>
<div class="grid">
<div><label>اللغة</label><select id="lang"><option value="ar">عربي</option><option value="en">إنجليزي</option><option value="both">الاتنين</option></select></div>
<div><label>الألوان</label><select id="colors"><option value="light">فاتح</option><option value="dark">غامق</option><option value="brand">ألوان البراند</option></select></div>
</div>
<button class="go" id="go" onclick="build()">ابنِ</button>
<p class="note" id="err"></p>
</div>
<div class="out" id="out"><h2 id="title" style="font-size:17px;margin:0 0 10px"></h2>
<iframe id="frame" sandbox="allow-scripts allow-forms allow-same-origin"></iframe>
<div class="links"><a id="open" target="_blank" rel="noopener">افتح في تاب جديد</a><a id="dl">نزّل الملف</a></div>
<p class="note">الرابط شغّال على نفس السيرفر. الملف بينزل لوحده على أي متصفح.</p></div>
</div><script>__JS__</script></body></html>"""


def studio_page() -> str:
    return STUDIO_HTML.replace("__CSS__", STUDIO_CSS).replace("__JS__", STUDIO_JS)


DOC_PROMPT = """اكتب مستند عربي منظم عن الموضوع ده، جاهز للاستخدام.
رجّع JSON بس: {"title":"عنوان قصير","sub":"سطر وصف","sections":[{"h":"عنوان القسم","p":["فقرة","فقرة"]}]}
٤ أقسام، كل قسم فقرة أو اتنين، كلام عملي مفيد ومطابق للموضوع، مفيش حشو ولا إيموجي.
الموضوع: %s"""


def _note(msg: str) -> None:
    try:
        import logging  # noqa: PLC0415
        logging.getLogger("app").warning("%s", msg)
    except Exception:  # noqa: BLE001
        pass


def _model_sync(prompt: str, timeout: int = 60, cap: int | None = None) -> str:
    """نداء موديل من داخل thread الـFlask عبر loop البوت — بيرجع نص فاضي لو مش متاح."""
    try:
        import asyncio  # noqa: PLC0415
        import app as _app  # noqa: PLC0415
        loop = (_app._holder or {}).get("loop")
        ai = (_app._holder or {}).get("ai")
        if loop is None or ai is None:
            return ""
        mgr = getattr(ai, "manager", None)
        if mgr is None:
            return ""
        fut = asyncio.run_coroutine_threadsafe(
            mgr.chat([{"role": "user", "content": prompt}], cap=cap), loop)
        reply = fut.result(timeout=timeout)
        text = getattr(reply, "text", "") or ""
        if not text.strip():
            _note("model returned empty text")
        return text
    except Exception as exc:  # noqa: BLE001
        _note("model call failed: %s: %s" % (type(exc).__name__, str(exc)[:180]))
        return ""


def fill_doc(spec: dict) -> dict:
    text = _model_sync(DOC_PROMPT % (spec.get("topic") or spec["title"]))
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            if isinstance(data.get("title"), str) and len(data["title"]) >= 2:
                spec["title"] = data["title"].strip()[:70]
            if isinstance(data.get("sub"), str) and len(data["sub"]) >= 4:
                spec["sub"] = data["sub"].strip()[:160]
            body = []
            for sec in (data.get("sections") or [])[:6]:
                head = str(sec.get("h") or "").strip()
                paras = sec.get("p") or []
                if head and paras:
                    body.append((head, [str(x) for x in paras][:3]))
            if body:
                spec["doc_body"] = body
        except Exception:  # noqa: BLE001
            pass
    if not spec.get("doc_body"):
        ar = spec.get("base") != "en"
        t = spec.get("topic") or spec["title"]
        spec["doc_body"] = (
            [("الفكرة العامة", ["%s — المستند ده بيجمع أهم النقاط بشكل مرتب وجاهز للاستخدام." % t]),
             ("اللي محتاجه", ["حدد الهدف من المستند", "اكتب النقاط الأساسية", "راجع الأرقام والأسماء"]),
             ("الخطوات", ["ابدأ بالأهم", "قسّم الشغل على أيام", "راجع النتيجة قبل التسليم"]),
             ("ملاحظات", ["تقدر تعدّل أي قسم وتنزّل نسخة جديدة في أي وقت."])]
            if ar else
            [("Overview", ["%s — a short, ready-to-use document." % t]),
             ("What you need", ["Set the goal", "List the key points", "Check numbers and names"]),
             ("Steps", ["Start with what matters", "Split the work by day", "Review before sending"]),
             ("Notes", ["Edit any section and download a new copy any time."])])
    return spec


_VIDEO_JOBS: dict = {}


def _video_job_start(topic: str, values: dict) -> str:
    """فيديو من صفحة الويب: شغل في thread وحدّه الأعلى، والصفحة بتسأل على حالته."""
    import threading  # noqa: PLC0415
    job_id = secrets.token_hex(5)
    seconds = 10 if str(values.get("duration")) == "10" else (
        60 if str(values.get("duration")) == "60" else 30)
    _VIDEO_JOBS[job_id] = {"state": "running", "at": int(time.time()), "title": topic[:70]}

    def worker():
        try:
            import asyncio  # noqa: PLC0415
            import videomake  # noqa: PLC0415
            work = os.path.join(videomake.VID_DIR, job_id)
            voice = {"arabic": "ar-SA-HamedNeural", "foreign": "en-US-GuyNeural"}.get(
                str(values.get("voice") or ""), "ar-EG-ShakirNeural")
            result = asyncio.run(videomake.build_video(topic, work, seconds=seconds, voice=voice))
            if not result.get("ok"):
                _VIDEO_JOBS[job_id].update(state="error", note=result.get("error") or "render")
                return
            name = job_id + ".mp4"
            target = os.path.join(videomake.VID_DIR, name)
            try:
                import shutil  # noqa: PLC0415
                shutil.copyfile(result["file"], target)
            except Exception:  # noqa: BLE001
                pass
            _VIDEO_JOBS[job_id].update(state="done", url="/v/" + name,
                                       seconds=result.get("seconds"),
                                       title=(result.get("caption") or topic)[:70])
        except Exception as exc:  # noqa: BLE001
            _VIDEO_JOBS[job_id].update(state="error", note=type(exc).__name__)

    threading.Thread(target=worker, daemon=True).start()
    return job_id


def _store_sync(slug: str, html_text: str, meta: dict) -> bool:
    try:
        import site_pages  # noqa: PLC0415
        return bool(site_pages._kv_put(KV_PREFIX + slug,
                                       {"html": html_text, "meta": meta,
                                        "at": int(time.time())}))
    except Exception:  # noqa: BLE001
        return False


def apply_edit(slug: str, ask: str) -> tuple[bool, str, int]:
    """يعدّل صفحة موجودة على نفس الـslug. بيرجع (نجح؟، رسالة، حجم)."""
    rec = fetch(slug)
    if rec is KV_DOWN:
        return False, "لسه بجهز، جرّب بعد ثانية", 0
    if not rec:
        return False, "مفيش حاجة بالرابط ده", 0
    ask = (ask or "").strip()[:400]
    if not ask:
        return False, "اكتب التعديل المطلوب", 0
    html_new = _quick_edit(rec.get("html") or "", ask)
    if not html_new:
        prompt = ("ده كود صفحة HTML شغالة. عدّلها حسب الطلب، وارجع HTML كامل بس "
                  "من غير أي شرح ومن غير ```:\n\nالطلب: %s\n\nالكود:\n%s"
                  % (ask, (rec.get("html") or "")[:12000]))
        out = (_model_sync(prompt, timeout=70, cap=2600) or "").strip()
        a, b = out.find("<!doctype"), out.rfind("</html>")
        if a < 0 or b <= a:
            a, b = out.find("<html"), out.rfind("</html>")
        if a < 0 or b <= a:
            _note("edit model unusable: %r" % out[:120])
            return False, "مش عارف أعدّل الطلب ده — جرّب صيغة أوضح", 0
        html_new = out[a:b + 7]
    meta = dict(rec.get("meta") or {})
    meta["at"] = int(time.time())
    meta["edited"] = True
    if not _store_sync(slug, html_new, meta):
        return False, "الحفظ فشل", 0
    back = fetch(slug)
    ok = bool(back) and back is not KV_DOWN and back.get("html") == html_new
    return ok, ("اتعدّل" if ok else "الحفظ مش متأكد منه"), len(html_new)


try:  # نفس أسلوب onboard_boot: مفيش تعديل في app.py غير سطر الاستيراد
    import flask as _flask  # noqa: PLC0415

    _orig_init = _flask.Flask.__init__

    def _patched_init(self, *a, **kw):
        _orig_init(self, *a, **kw)
        try:
            register(self)
        except Exception:  # noqa: BLE001
            pass

    if getattr(_flask.Flask.__init__, "_appbuild", False) is not True:
        _patched_init._appbuild = True
        _flask.Flask.__init__ = _patched_init
except Exception:  # noqa: BLE001
    pass


# --------------------------------------------------------------- archetypes
def _f(k, ar, en, t="text", req=False, opts=None, money=False):
    return {"k": k, "ar": ar, "en": en, "t": t, "req": req, "opts": opts or [], "money": money}


def _o(ar, en, v):
    return [ar, en, v]


ARCH = {
    "tasks": {
        "ar": ("مهامي", "كل مهامك في مكان واحد — ضيف، خلّص، وتابع"),
        "en": ("My tasks", "Everything you need to do, in one place"),
        "fields": [_f("title", "المهمة", "Task", req=True),
                   _f("due", "الموعد", "Due", t="date"),
                   _f("prio", "الأولوية", "Priority", t="select",
                      opts=[_o("عالي", "High", "high"), _o("متوسط", "Medium", "mid"),
                            _o("منخفض", "Low", "low")]),
                   _f("done", "خلصت", "Done", t="check")],
        "seed": {"ar": [{"title": "أول مهمة — جرب تعدلها", "due": "", "prio": "high", "done": 0},
                        {"title": "تاني مهمة", "due": "", "prio": "mid", "done": 0},
                        {"title": "حاجة خلصتها", "due": "", "prio": "low", "done": 1}],
                 "en": [{"title": "First task — try editing it", "due": "", "prio": "high", "done": 0},
                        {"title": "Second task", "due": "", "prio": "mid", "done": 0},
                        {"title": "Something already done", "due": "", "prio": "low", "done": 1}]},
        "icon": "✓",
    },
    "notes": {
        "ar": ("ملاحظاتي", "اكتب وسجّل كل حاجة — بحث سريع وتنظيم بالتصنيف"),
        "en": ("My notes", "Write it down — quick search, sorted by tag"),
        "fields": [_f("title", "العنوان", "Title", req=True),
                   _f("body", "النص", "Text", t="long"),
                   _f("tag", "التصنيف", "Tag", t="select",
                      opts=[_o("شغل", "Work", "work"), _o("شخصي", "Personal", "personal"),
                            _o("أفكار", "Ideas", "ideas")])],
        "seed": {"ar": [{"title": "أول ملاحظة", "body": "اضغط على أي ملاحظة عشان تعدلها أو تمسحها.",
                         "tag": "ideas"}],
                 "en": [{"title": "First note", "body": "Tap any note to edit or delete it.",
                         "tag": "ideas"}]},
        "icon": "✎",
    },
    "expenses": {
        "ar": ("مصاريفي", "سجّل كل مبلغ واعرف رايح فين — الإجمالي بيتحسب لوحده"),
        "en": ("My expenses", "Log every amount and see where it goes — totals add up"),
        "fields": [_f("title", "البند", "Item", req=True),
                   _f("amount", "المبلغ", "Amount", t="number", req=True, money=True),
                   _f("cat", "التصنيف", "Category", t="select",
                      opts=[_o("أكل", "Food", "food"), _o("مواصلات", "Transport", "ride"),
                            _o("فواتير", "Bills", "bills"), _o("تاني", "Other", "other")]),
                   _f("date", "التاريخ", "Date", t="date")],
        "seed": {"ar": [{"title": "مثال — غدا", "amount": 120, "cat": "food", "date": ""}],
                 "en": [{"title": "Example — lunch", "amount": 120, "cat": "food", "date": ""}]},
        "icon": "₤",
    },
    "clients": {
        "ar": ("عملائي", "كل عميل وحالته ومكالمته في سطر واحد"),
        "en": ("My clients", "Every client, their status and phone in one place"),
        "fields": [_f("name", "الاسم", "Name", req=True),
                   _f("phone", "التليفون", "Phone", t="tel"),
                   _f("status", "الحالة", "Status", t="select",
                      opts=[_o("جديد", "New", "new"), _o("متابعة", "Following up", "follow"),
                            _o("تم", "Closed", "done")]),
                   _f("note", "ملاحظة", "Note", t="long")],
        "seed": {"ar": [{"name": "عميل تجريبي", "phone": "", "status": "new", "note": "بيانات تجريبية — امسحها وابدأ"}],
                 "en": [{"name": "Sample client", "phone": "", "status": "new", "note": "Sample row — delete it and start"}]},
        "icon": "☰",
    },
    "bookings": {
        "ar": ("الحجوزات", "احجز ميعاد وسجّل بيانات العميل — كل حجز في كارت"),
        "en": ("Bookings", "Book a slot and keep the details — one card per booking"),
        "fields": [_f("name", "الاسم", "Name", req=True),
                   _f("phone", "التليفون", "Phone", t="tel"),
                   _f("service", "الخدمة", "Service", t="select",
                      opts=[_o("استشارة", "Consultation", "cons"), _o("جلسة", "Session", "session"),
                            _o("زيارة", "Visit", "visit")]),
                   _f("date", "اليوم", "Date", t="date"),
                   _f("time", "الساعة", "Time", t="time")],
        "seed": {"ar": [{"name": "حجز تجريبي", "phone": "", "service": "cons", "date": "", "time": ""}],
                 "en": [{"name": "Sample booking", "phone": "", "service": "cons", "date": "", "time": ""}]},
        "icon": "◷",
    },
    "study": {
        "ar": ("كروت المذاكرة", "كارت قدام وكارت ورا — اضغط تتقلب، وذاكر بالتكرار"),
        "en": ("Flashcards", "Front and back — tap to flip and revise"),
        "fields": [_f("front", "الوش", "Front", req=True),
                   _f("back", "الضهر", "Back", req=True),
                   _f("tag", "المادة", "Subject", t="select",
                      opts=[_o("أساسي", "Core", "core"), _o("مراجعة", "Revision", "rev")])],
        "seed": {"ar": [{"front": "اضغط الكارت", "back": "ده الضهر — حط هنا الإجابة", "tag": "core"}],
                 "en": [{"front": "Tap the card", "back": "This is the back — put the answer here", "tag": "core"}]},
        "icon": "◎",
    },
    "store": {
        "ar": ("المتجر", "اعرض منتجاتك، والعميل يحط في السلة ويكمّل أوردر"),
        "en": ("Store", "Show your products, let people add to cart and order"),
        "fields": [_f("name", "المنتج", "Product", req=True),
                   _f("price", "السعر", "Price", t="number", req=True, money=True),
                   _f("cat", "القسم", "Section", t="select",
                      opts=[_o("جديد", "New", "new"), _o("الأكثر طلبًا", "Popular", "hot")]),
                   _f("desc", "الوصف", "Description", t="long")],
        "seed": {"ar": [{"name": "منتج ١", "price": 250, "cat": "hot", "desc": "غيّر الاسم والسعر من الإعدادات"},
                        {"name": "منتج ٢", "price": 400, "cat": "new", "desc": "منتج تاني جاهز للتعديل"}],
                 "en": [{"name": "Product 1", "price": 250, "cat": "hot", "desc": "Rename it and set the price"},
                        {"name": "Product 2", "price": 400, "cat": "new", "desc": "A second product, ready to edit"}]},
        "icon": "▤",
    },
    "generic": {
        "ar": ("قائمتي", "سجّل عناصرك، ابحث فيها، وشوف الأرقام"),
        "en": ("My list", "Add items, search them and see the numbers"),
        "fields": [_f("title", "الاسم", "Name", req=True),
                   _f("value", "قيمة", "Value", t="number"),
                   _f("status", "الحالة", "Status", t="select",
                      opts=[_o("مفتوح", "Open", "open"), _o("شغال", "In progress", "prog"),
                            _o("خلص", "Done", "done")]),
                   _f("note", "ملاحظة", "Note", t="long")],
        "seed": {"ar": [{"title": "عنصر تجريبي", "value": 0, "status": "open", "note": "عدّله أو امسحه"}],
                 "en": [{"title": "Sample item", "value": 0, "status": "open", "note": "Edit or delete it"}]},
        "icon": "≡",
    },
}

_KEYWORDS = [
    ("tasks", ("مهام", "مهمة", "تاسك", "task", "todo", "to-do", "checklist")),
    ("notes", ("ملاحظ", "نوت", "مذكر", "note", "journal", "diary")),
    ("expenses", ("مصاريف", "مصروف", "ميزاني", "حسابات", "فلوس", "expense", "budget", "spending")),
    ("clients", ("عميل", "عملاء", "كلاينت", "crm", "client", "customer")),
    ("bookings", ("حجز", "حجوزات", "مواعيد", "ميعاد", "booking", "appointment", "reserve")),
    ("study", ("مذاكر", "كروت", "امتحان", "فلاش", "quiz", "flashcard", "study", "exam")),
    ("store", ("متجر", "منتج", "بيع", "سلة", "shop", "store", "product", "cart", "ecommerce",
               "ملابس", "محل", "بوتيك", "فساتين", "أزياء", "موضة", "fashion", "clothes", "boutique")),
]


def detect_archetype(topic: str, intent: str) -> str:
    low = (topic or "").lower()
    for key, words in _KEYWORDS:
        if any(w in low for w in words):
            return key
    return "store" if intent == "website" and any(w in low for w in ("متجر", "shop")) else "generic"


# ------------------------------------------------------------------ strings
_S = {
    "add": ("إضافة", "Add"), "edit": ("تعديل", "Edit"), "del": ("مسح", "Delete"),
    "save": ("حفظ", "Save"), "cancel": ("رجوع", "Back"), "search": ("بحث…", "Search…"),
    "all": ("الكل", "All"), "home": ("الرئيسية", "Home"), "list": ("القائمة", "List"),
    "stats": ("الأرقام", "Numbers"), "settings": ("الإعدادات", "Settings"),
    "empty": ("مفيش حاجة هنا لسه — اضغط إضافة وابدأ.", "Nothing here yet — tap Add to start."),
    "required": ("محتاج تكتب ", "Please fill "), "saved": ("تم الحفظ ✓", "Saved ✓"),
    "deleted": ("اتمسح", "Deleted"), "total": ("الإجمالي", "Total"),
    "count": ("العدد", "Count"), "theme": ("الشكل", "Theme"), "light": ("فاتح", "Light"),
    "dark": ("غامق", "Dark"), "lang": ("اللغة", "Language"), "reset": ("تصفير البيانات", "Reset data"),
    "export": ("تنزيل نسخة", "Export"), "logout": ("خروج", "Sign out"),
    "login": ("دخول", "Sign in"), "pass_set": ("اختار رمز دخول (٤ أرقام أو أكتر)", "Choose a passcode (4+ characters)"),
    "pass_enter": ("اكتب رمز الدخول", "Enter your passcode"), "pass_wrong": ("الرمز مش مظبوط، جرب تاني", "Wrong passcode, try again"),
    "pass_forgot": ("نسيت الرمز؟ امسح البيانات وابدأ من جديد", "Forgot it? Reset the data and start again"),
    "cart": ("السلة", "Cart"), "checkout": ("إتمام الطلب", "Checkout"), "orders": ("الطلبات", "Orders"),
    "name": ("الاسم", "Name"), "phone": ("التليفون", "Phone"), "address": ("العنوان", "Address"),
    "thanks": ("تم تسجيل طلبك ✓ هنكلمك على الرقم اللي كتبته.", "Order saved ✓ we'll call the number you left."),
    "copied": ("اتنسخ ✓", "Copied ✓"), "copy": ("نسخ الطلب", "Copy order"),
    "new": ("جديد", "New"), "done": ("خلص", "Done"), "progress": ("خلصت", "Done"),
    "recent": ("آخر اللي اتضاف", "Recently added"), "quick": ("إضافة سريعة", "Quick add"),
    "no_orders": ("مفيش طلبات لسه.", "No orders yet."), "price": ("السعر", "Price"),
    "qty": ("الكمية", "Qty"), "order_no": ("رقم الطلب", "Order no."), "total_price": ("الإجمالي", "Total"),
    "contact": ("تواصل معانا", "Contact us"), "send": ("إرسال", "Send"),
    "sent": ("وصلتنا رسالتك ✓", "Message received ✓"), "message": ("رسالتك", "Your message"),
    "features": ("إيه اللي بيميزنا", "What you get"), "pricing": ("الأسعار", "Pricing"),
    "faq": ("أسئلة متكررة", "FAQ"), "start": ("ابدأ دلوقتي", "Start now"),
    "sections": ("الخدمات", "Services"), "clients_say": ("آراء العملاء", "What people say"),
    "empty_cart": ("السلة فاضية", "Your cart is empty"), "add_cart": ("ضيف للسلة", "Add to cart"),
    "in_cart": ("في السلة ✓", "In cart ✓"), "sum": ("الإجمالي", "Sum"),
    "avg": ("المتوسط", "Average"), "by": ("حسب", "By"), "flip": ("اقلب الكارت", "Flip"),
    "prev": ("السابق", "Prev"), "next": ("التالي", "Next"), "of": ("من", "of"),
}


def S(key: str, lang: str) -> str:
    pair = _S.get(key) or (key, key)
    return pair[1] if lang == "en" else pair[0]


_PREFIX = ("اعمل", "أعمل", "اعملي", "عايز", "عاوز", "محتاج", "محتاجة", "صمم", "انشئ", "أنشئ",
           "انشي", "جهز", "جهّز", "طلع", "برمج", "ابني", "أبني", "موقع", "تطبيق", "ابلكيشن",
           "أبليكيشن", "لاندنج", "صفحة", "make", "build", "create", "i want", "i need",
           "a website", "website", "an app", "app", "for my", "for")


def _title_from(topic: str) -> str:
    """اسم طبيعي من الطلب: يشيل أفعال الطلب وكلمة موقع/تطبيق."""
    text = re.split(r"[.،\n!؟?]", (topic or "").strip())[0].strip()
    changed = True
    while changed and text:
        changed = False
        for word in _PREFIX:
            low = text.lower()
            if low.startswith(word + " ") or low.startswith(word + "ال"):
                text = text[len(word):].lstrip(" :ال").strip()
                changed = True
                break
    text = text.strip(" :،-")
    return text[:60] if len(text) >= 3 else ""


_PLACEHOLDER = ("عنصر تجريبي", "بيانات تجريبية", "حجز تجريبي", "عميل تجريبي", "منتج ١",
                "منتج ٢", "مثال —", "Sample", "sample row", "قيمة", "First task", "First note")


def seed_from_facts(spec: dict) -> dict:
    """صفوف البداية من وصف صاحب الحساب — أسماء وأسعار حقيقية، مش placeholders."""
    rows = spec.get("seed") or []
    blob = json.dumps(rows, ensure_ascii=False)
    if rows and not any(w in blob for w in _PLACEHOLDER):
        return spec
    c = spec.get("content") or {}
    items = c.get("items") or []
    f = _facts(spec.get("topic") or "")
    nums = [n for n in f["nums"] if 20 <= n <= 200000]
    arch = spec.get("archetype")
    keys = {x["k"] for x in spec.get("fields") or []}
    out = []
    if arch == "store" and items and {"name", "price"} <= keys:
        for i, it in enumerate(items[:4]):
            out.append({"name": it.get("name"), "price": it.get("price"),
                        "cat": "hot" if i == 0 else "new", "desc": it.get("desc")})
    elif arch == "expenses" and nums and "amount" in keys:
        for n in nums[:3]:
            out.append({"title": "مصروف %s جنيه" % n, "amount": n, "cat": "other", "date": ""})
    elif arch == "bookings":
        svc = "كشف" if "كشف" in (spec.get("topic") or "") else "حجز"
        price = nums[0] if nums else ""
        who = ["سارة أحمد", "منى خالد"]
        for i in range(2):
            out.append({"name": who[i], "phone": "",
                        "service": "cons", "date": "", "time": "",
                        "note": ("%s %s جنيه" % (svc, price)) if price else svc})
    # ممنوع نحط نص طلب صاحب الحساب كصفوف — ده أوضح دليل على قالب عام
    if not out:
        blob = json.dumps(spec.get("seed") or [], ensure_ascii=False)
        if any(w in blob for w in _PLACEHOLDER):
            spec["seed"] = []
    if out:
        spec["seed"] = out
    return spec


_APP_WORDS = ("حجز", "حجوزات", "مواعيد", "ميعاد", "حاسبة", "احسب", "حساب", "تتبع", "متابعة",
              "مهام", "مهمة", "مصاريف", "ميزانية", "فاتورة", "مخزون", "كروت", "مذاكرة", "امتحان",
              "booking", "appointment", "calculator", "tracker", "todo", "expenses", "inventory")
_SITE_WORDS = ("مطعم", "كافيه", "كافي", "قهوة", "كشري", "مشويات", "حلويات", "محل", "متجر", "بوتيك",
               "صيدلية", "عيادة", "مركز", "معرض", "شركة", "استوديو", "جيم", "نادي", "سوبر ماركت",
               "منيو", "menu", "restaurant", "cafe", "shop", "store", "clinic", "bakery")


def guess_intent(topic: str) -> str:
    """نوع المشروع من وصف الطلب: نشاط (مطعم/محل/كافيه) = موقع، أداة (حجز/حاسبة/تتبع) = تطبيق."""
    low = (topic or "").lower()
    if any(w in low for w in _APP_WORDS):
        return "app"
    if any(w in low for w in _SITE_WORDS):
        return "website"
    return ""


_BIZ_WORDS = ("كوافير", "حلاق", "مطعم", "كافيه", "كافي", "قهوة", "مشويات", "كشري", "حلويات",
              "محل", "متجر", "بوتيك", "صيدلية", "عيادة", "معرض", "جيم", "مغسلة", "ورشة")
_BIZ_FUNCTION = {"كوافير": "حجز مواعيد", "حلاق": "حجز مواعيد", "مطعم": "منيو وأسعار",
                 "كافيه": "منيو وأسعار", "كافي": "منيو وأسعار", "قهوة": "منيو وأسعار",
                 "مشويات": "منيو وأسعار", "كشري": "منيو وأسعار", "حلويات": "منيو وأسعار",
                 "محل": "منتجات وأسعار", "متجر": "منتجات وأسعار", "بوتيك": "منتجات وأسعار",
                 "صيدلية": "منتجات وأسعار", "عيادة": "حجز مواعيد", "معرض": "منتجات وأسعار",
                 "جيم": "حجز مواعيد", "مغسلة": "حجز مواعيد", "ورشة": "حجز مواعيد"}


def fix_title(spec: dict) -> dict:
    """الاسم لازم يوصّف النشاط اللي المستخدم قاله — لو الموديل اخترع هوية مخالفة نستخدم اسم محايد."""
    topic = (spec.get("topic") or "").lower()
    biz = next((w for w in _BIZ_WORDS if w in topic), "")
    if not biz:
        return spec
    title = str(spec.get("title") or "")
    if biz in title:
        return spec
    # اسم براند صريح في الطلب؟ سيب الاسم زي ما هو
    m = re.search(r"(?:اسمه|اسمها|باسم|اسم المحل|اسم المطعم|اسم الكافيه)\s+"
                  r"([^\s،,.]+(?:\s+[^\s،,.]+){0,3})", spec.get("topic") or "")
    if m:
        brand = m.group(1).strip()
        if brand and (brand in title or any(w in title for w in brand.split() if len(w) > 2)):
            return spec
    # الاسم بيتغيّر بس لو فيه نوع نشاط مخالف للنشاط المذكور
    other = [w for w in _BIZ_WORDS if w != biz and w in title]
    if not other:
        return spec
    spec["title"] = "%s — %s" % (biz, _BIZ_FUNCTION.get(biz, "موقع"))
    _note("title fixed to match topic: %r (was %r)" % (spec["title"], title[:40]))
    return spec


def make_file(topic: str, fmt: str = "pdf"):
    """ملف جاهز (PDF/Word/Excel/PPT) من وصف الطلب — بيرجع (bytes, name) أو None."""
    if _fm is None or not (topic or "").strip():
        return None
    fmt = fmt if fmt in ("pdf", "docx", "xlsx", "pptx") else "pdf"
    try:
        return _fm.make(fmt, file_spec_from_topic(topic, fmt))
    except Exception as exc:  # noqa: BLE001
        _note("make_file failed: %s: %s" % (type(exc).__name__, str(exc)[:120]))
        return None


def make_spec(intent: str, values: dict, topic: str, ui_lang: str = "ar") -> dict:
    lang = (values.get("lang") or ("en" if ui_lang == "en" else "ar")).lower()
    if lang not in ("ar", "en", "both"):
        lang = "ar"
    base = "en" if lang == "en" else "ar"
    arch = detect_archetype(topic, intent)
    A = ARCH[arch]
    title, sub = A[base]
    raw = (topic or "").strip()
    short = _title_from(raw)
    if short:
        title = re.sub(r"^(موقع|تطبيق|صفحة|لاندنج)\s+(لـ|ل|عن)?\s*", "", short).strip() or short
    cl = _clauses(raw)
    if len(cl) > 1 and 8 <= len(cl[1]) <= 90:
        sub = cl[1]
    spec = {
        "intent": intent, "archetype": arch, "topic": raw, "lang": lang, "base": base,
        "title": title, "sub": sub,
        "icon": (title.strip()[:1] if base == "ar" and title.strip() else A["icon"]),
        "fields": [dict(f) for f in A["fields"]],
        "seed": A["seed"].get(base) or A["seed"]["ar"],
        "theme": values.get("colors") if values.get("colors") in ("light", "dark", "brand") else "light",
        "login": False,  # التطبيق بيفتح على المحتوى مباشرة — مفيش شاشة قفل
        "pay": (values.get("pay") or "no") == "yes",
        "screens": str(values.get("screens") or "5"),
        "audience": values.get("audience") or "public",
        "kind": values.get("kind") or "landing",
        "pages": str(values.get("pages") or "1"),
        "slug": new_slug(),
    }
    if intent == "doc":
        spec["archetype"] = "doc"
        spec["fields"] = []
        spec["seed"] = []
        spec["tabs"] = []
    if intent == "website" and spec["kind"] == "shop":
        spec["archetype"] = "store"
        spec["fields"] = [dict(f) for f in ARCH["store"]["fields"]]
        spec["seed"] = ARCH["store"]["seed"].get(base) or ARCH["store"]["seed"]["ar"]
        spec["pay"] = True
    spec["palette"] = pick_palette(spec.get("topic") or title, spec.get("archetype"))
    spec["content"] = fallback_content(spec)
    spec["file_name"] = re.sub(r"[^\w\u0600-\u09FF]+", "-", (title or "app"))[:40] or "app"
    spec["file_name"] = spec["file_name"].strip("-") + ".html"
    spec["tabs"] = _tabs(spec)
    return seed_from_facts(spec)


GENERIC_WORDS = ("موقع الكتروني متطور", "موقع إلكتروني متطور", "ابني موقعك الاحترافي",
                 "منصة رقمية متكاملة", "سرعة فائقة", "تصميم عصري", "استضافة سحابية",
                 "دعم فني", "حلول تقنية", "كل ما تحتاجه في مكان واحد")


def _generic_copy(text) -> bool:
    """كلام قالب فاضي مالوش علاقة بالنشاط — بنرفضه ونبني من وصف صاحب الحساب."""
    t = (text or "").strip()
    return bool(t) and any(w in t for w in GENERIC_WORDS)


def _tabs(spec: dict) -> list:
    tabs = ["home", "list", "add"]
    want = {"3": 3, "5": 5, "7": 7}.get(str(spec.get("screens")), 5)
    if want >= 5:
        tabs += ["stats", "settings"]
    if want >= 7:
        tabs.insert(4, "cart" if spec.get("pay") else "about")
    return tabs


# ------------------------------------------------------- model enrichment
_COPY_PROMPT = """اكتب محتوى عربي حقيقي لتطبيق/موقع، من وصف صاحب الحساب. رجّع JSON بس بدون شرح:
{"title":"اسم قصير (٤ كلمات كحد أقصى)","sub":"سطر وصف واحد",
 "labels":{"<field>":"اسم الحقل بالعربي كما يليق بالموضوع"},
 "seed":[{"<field>":"قيمة"}],
 "hero":"عنوان كبير للصفحة الأولى","hero_sub":"سطر تحته",
 "features":[{"0":"عنوان ميزة","1":"سطر شرح"}],
 "items":[{"name":"اسم","price":500,"desc":"سطر"}],
 "about":"سطرين عن النشاط","cta":"نص الزرار",
 "why":"عنوان قسم المميزات اللي يخص النشاط (٣ كلمات)",
 "img":"English photo prompt of THIS business: the place and its products, 10 words max"}
القواعد الصارمة:
- استخدم أي اسم أو سعر أو مدينة أو رقم مذكور في الوصف بالحرف، من غير تغيير.
- seed من ٣ لـ٤ صفوف واقعية بنفس أسماء وأرقام الوصف.
- items لازم ٣ عناصر على الأقل، كل واحد بسعر رقمي حقيقي من الوصف.
- ممنوع تمامًا: «عنصر تجريبي»، «مثال»، «بيانات تجريبية»، «Sample»، «قيمة»، «0»، أو أي كلام عن إنها أمثلة.
- ممنوع وصف عام يصلح لأي حد؛ كل سطر لازم يخص النشاط ده بالذات.
- لو الوصف مش فيه اسم براند: اقترح اسم تجاري عربي قصير ومحدد وابدأ بيه العنوان.
- ممنوع تغيّر نوع النشاط المذكور في الوصف: «كوافير» = كوافير رجالي مش صالون تجميل نسائي،
  و«مطعم» = مطعم مش كافيه. الاسم المقترح لازم يوصّف نفس النشاط بالظبط.
- العنوان لازم يذكر النشاط نفسه (مثال: «حلويات أم علي — حلويات بيتي في المعادي»).
- خلي الرد قصير جدًا: JSON من سطر واحد، مفيش شرح ولا مقدمات، وكل قيمة جملة واحدة قصيرة.
- اكتب عربي فصيح سليم: ممنوع كلام مكسور أو عامي غلط، وممنوع «تفصل» بمعنى تقعد.
- حقل img بالإنجليزي وبيوصف المكان والمنتج بتاعه بالظبط (مش شخص ولا كلام عام).
- ممنوع تمامًا أي عنوان أو سطر من دول: «موقع الكتروني متطور»، «ابني موقعك الاحترافي»،
  «منصة رقمية متكاملة»، «سرعة فائقة»، «تصميم عصري»، «استضافة سحابية»، «دعم فني»، «حلول تقنية»،
  وكمان «لماذا تختارنا»، «لماذا نحن»، «مميزاتنا» — عنوان قسم المميزات لازم يذكر النشاط نفسه.
الوصف: %s
الحقول: %s"""


async def enrich(spec: dict, hint: str = "") -> dict:
    """محتوى من الموديل لو رجع صح؛ غير كده الافتراضي بيفضل زي ما هو."""
    if spec.get("base") != "ar":
        return spec
    try:
        import ai_bot  # noqa: PLC0415
        mgr = getattr(ai_bot, "manager", None)
        if mgr is None:
            return spec
        import asyncio  # noqa: PLC0415
        fields = ", ".join(f["ar"] for f in spec["fields"])
        prompt = _COPY_PROMPT % (spec["topic"] or spec["title"], fields)
        if hint:
            prompt += "\nمطلوب بالظبط: " + hint
        reply = await asyncio.wait_for(
            mgr.chat([{"role": "user", "content": prompt}], cap=1400), timeout=25)
        text = (getattr(reply, "text", "") or getattr(reply, "content", "") or "")
        _note("enrich reply len=%d head=%r" % (len(text), text[:80]))
        raw = (text or "").strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
            raw = re.sub(r"\s*```\s*$", "", raw)
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            _note("enrich: no json in reply: %r" % raw[:120])
            return spec
        try:
            data = json.loads(raw[start:end + 1])
        except Exception as exc:  # noqa: BLE001
            # الرد ساعات بيتقطع في النص — بنستخرج الحقول المفردة بالـregex بدل ما نرميه كله
            data = {}
            for _k in ("title", "sub", "hero", "hero_sub", "about", "cta"):
                _m = re.search(r'"%s"\s*:\s*"([^"\\]{2,200})"' % _k, raw)
                if _m:
                    data[_k] = _m.group(1).strip()
            _note("enrich json error: %s: salvaged=%d %r"
                  % (type(exc).__name__, len(data), raw[start:start + 80]))
            if not data:
                return spec
        if (isinstance(data.get("title"), str) and 2 <= len(data["title"]) <= 60
                and not _generic_copy(data["title"])):
            spec["title"] = data["title"].strip()
        if (isinstance(data.get("sub"), str) and 4 <= len(data["sub"]) <= 140
                and not _generic_copy(data["sub"])):
            spec["sub"] = data["sub"].strip()
        labels = data.get("labels") or {}
        if isinstance(labels, dict):
            for f in spec["fields"]:
                val = labels.get(f["k"])
                if isinstance(val, str) and 1 <= len(val.strip()) <= 24:
                    f["ar"] = val.strip()
        keys = {f["k"] for f in spec["fields"]}
        rows = []
        for row in (data.get("seed") or [])[:4]:
            if not isinstance(row, dict):
                continue
            clean = {k: row.get(k) for k in keys if row.get(k) not in (None, "")}
            if clean:
                rows.append(clean)
        if rows:
            spec["seed"] = rows
        content = spec.get("content") or {}
        if isinstance(data.get("img"), str) and 6 <= len(data["img"].strip()) <= 160:
            content["img"] = data["img"].strip()
        if isinstance(data.get("why"), str) and 3 <= len(data["why"].strip()) <= 60:
            content["why"] = data["why"].strip()
        for key, limit in (("hero", 90), ("hero_sub", 140), ("about", 260), ("cta", 24)):
            val = data.get(key)
            if (isinstance(val, str) and 2 <= len(val.strip()) <= limit
                    and not _generic_copy(val)):
                content[key] = val.strip()
        feats = []
        for f in (data.get("features") or [])[:3]:
            if isinstance(f, dict):
                a, b = f.get("0") or f.get("title"), f.get("1") or f.get("body")
            elif isinstance(f, list) and len(f) >= 2:
                a, b = f[0], f[1]
            else:
                continue
            if (isinstance(a, str) and isinstance(b, str)
                    and not _generic_copy(a) and not _generic_copy(b)):
                feats.append((a.strip()[:60], b.strip()[:120]))
        if feats:
            content["features"] = feats
        items = []
        for it in (data.get("items") or [])[:4]:
            if isinstance(it, dict) and it.get("name"):
                items.append({"name": str(it["name"])[:40], "price": it.get("price"),
                              "desc": str(it.get("desc") or "")[:90]})
        if items:
            content["items"] = items
        # تطبيق حجز: خيارات الخدمة تبقى خدمات النشاط نفسه (حلاقة/دقن) مش «استشارة/جلسة»
        if spec.get("archetype") == "bookings":
            names = [str(i["name"]).strip() for i in items if 2 <= len(str(i["name"]).strip()) <= 24][:5]
            if len(names) >= 2:
                for f in spec["fields"]:
                    if f.get("k") == "service":
                        f["opts"] = [[n, n, "s%d" % _i] for _i, n in enumerate(names)]
                        for row in spec.get("seed") or []:
                            if isinstance(row, dict) and row.get("service") not in (None, ""):
                                row["service"] = f["opts"][0][2]
        spec["content"] = content
    except Exception:  # noqa: BLE001
        return spec
    return spec


# ------------------------------------------------------------------ design
FONT_LINK = ('<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
             '<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;900'
             '&family=Tajawal:wght@400;700;900&display=swap" rel="stylesheet">')

PALETTES = {
    "indigo": ("#4f46e5", "#0ea5a5", "#f5f6fb", "#12172b"),
    "plum":   ("#9d2b6b", "#e0729b", "#fdf5f8", "#2b1220"),
    "teal":   ("#0d7d76", "#f0a04b", "#f3faf9", "#0c2422"),
    "clay":   ("#c2410c", "#0f766e", "#fdf7f2", "#25140d"),
    "navy":   ("#1d4ed8", "#f59e0b", "#f4f6fc", "#0d1526"),
    "olive":  ("#4d7c0f", "#b45309", "#f8faf3", "#161f0c"),
}
_TOPIC_PALETTE = (
    (("ملابس", "موضة", "أزياء", "فساتين", "fashion", "clothes", "boutique"), "plum"),
    (("مطبخ", "أكل", "طعام", "كافيه", "مطعم", "حلويات", "food", "cafe", "bakery"), "clay"),
    (("عيادة", "طبيب", "أسنان", "صح", "clinic", "dental", "health"), "teal"),
    (("عقار", "شقة", "عقارات", "real", "estate", "property"), "navy"),
    (("مزرعة", "زراعة", "طبيعي", "organic", "farm"), "olive"),
)


def pick_palette(topic: str, archetype: str = "") -> str:
    low = (topic or "").lower()
    for words, name in _TOPIC_PALETTE:
        if any(w in low for w in words):
            return name
    return {"store": "plum", "expenses": "navy", "bookings": "teal",
            "clients": "indigo", "study": "olive", "notes": "clay"}.get(archetype, "indigo")


def palette_css(name: str) -> str:
    acc, acc2, bg, dark = PALETTES.get(name) or PALETTES["indigo"]
    return (":root{--acc:%s;--acc2:%s;--bg:%s;--ink:#141821;--card:#fff}"
            "[data-theme=dark]{--bg:%s;--card:#171d2c;--ink:#eef1f8}" % (acc, acc2, bg, dark))


# --------------------------------------------------- content from the brief
_NUM_RE = re.compile(r"[\d\u0660-\u0669]{2,}")
_CITY_RE = re.compile(r"(القاهرة|الجيزة|الإسكندرية|اسكندرية|المنصورة|طنطا|أسيوط|اسيوط|الأقصر|"
                      r"بورسعيد|السويس|الغردقة|شرم الشيخ|مدينة نصر|المعادي|المهندسين|6 أكتوبر)")


_AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def _ar_num(n) -> str:
    return str(n).translate(_AR_DIGITS)


def _facts(topic: str) -> dict:
    nums = []
    for n in _NUM_RE.findall(topic or ""):
        try:
            nums.append(int(n.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))))
        except Exception:  # noqa: BLE001
            pass
    city = (_CITY_RE.search(topic or "") or [None])[0]
    return {"nums": nums, "city": city, "topic": (topic or "").strip()}


def _clauses(topic: str) -> list:
    parts = [p.strip(" .،,") for p in re.split(r"[،,.]|\s-\s|—", topic or "") if p.strip()]
    return parts[:4]


def fallback_content(spec: dict) -> dict:
    """محتوى من وصف صاحب الحساب نفسه — أسماء وأرقام ومدينة بالحرف، مفيش placeholders."""
    f = _facts(spec.get("topic") or "")
    topic = f["topic"] or spec["title"]
    cl = _clauses(topic)
    city = f["city"] or "القاهرة"
    nums = sorted({n for n in f["nums"] if 20 <= n <= 200000})
    low, high = (nums[0], nums[-1]) if nums else (None, None)
    price_line = ""
    if low and high and low != high:
        price_line = "أسعار من %s لـ %s جنيه" % (_ar_num(low), _ar_num(high))
    elif low:
        price_line = "يبدأ من %s جنيه" % _ar_num(low)
    head = re.sub(r"^(موقع|تطبيق|صفحة|لاندنج)\s+(لـ|ل|عن)?\s*", "", cl[0] if cl else topic).strip()
    sub = " · ".join(cl[1:3]) if len(cl) > 1 else "توصيل لكل المحافظات"
    feats = []
    if price_line:
        feats.append((price_line, "أسعار واضحة من غير مفاجآت، والتحديث بيوصل أول بأول."))
    feats.append(("توصيل لكل المحافظات" if "توصيل" in topic else "خدمة قريبة منك",
                  "من %s لباقي المحافظات، والتواصل على واتساب في أي وقت." % city))
    feats.append(("اطلب في دقيقة" if "توصيل" in topic else "خطوة واحدة",
                  "اختار اللي يعجبك وابعتها لنا — من غير تسجيل ولا تطبيق تتنزّله."))
    nouns = ["فستان", "طقم", "بلوزة"]
    for words, ns in ((("ملابس", "فساتين", "أزياء", "موضة", "بوتيك"), ["فستان سواريه", "طقم كاجوال", "بلوزة ساتان"]),
                      (("أكل", "مطعم", "كافيه", "حلويات", "مخبز"), ["وجبة مشوية", "طبق حلو", "عرض عائلي"]),
                      (("أسنان", "عيادة", "طبيب", "clinic", "dental"), ["كشف أسنان", "تنظيف جير", "حشو تجميلي"]),
                      (("عقار", "شقة", "عقارات"), ["شقة غرفتين", "شقة ٣ غرف", "استوديو مفروش"])):
        if any(w in topic for w in words):
            nouns = ns
            break
    items = []
    tiers = [low, int((low + high) / 2) if low and high else None, high]
    for i, price in enumerate([t for t in tiers if t]):
        items.append({"name": nouns[i % len(nouns)], "price": price,
                      "desc": "من التشكيلة الحالية — متوفر بالمقاسات" if "ملابس" in topic else "متاح للحجز الآن"})
    offer = " · ".join(x for x in (price_line, ("توصيل لكل المحافظات" if "توصيل" in topic else ""),
                                   ("من %s" % city) if city else "") if x)
    return {"hero": head, "hero_sub": sub, "offer": offer, "features": feats[:3], "items": items,
            "about": ("%s — بنشتغل من %s، والتواصل والطلب على طول. %s."
                      % (spec["title"], city,
                         "توصيل لكل المحافظات." if "توصيل" in topic else "خدمة قريبة وسريعة.")),
            "cta": "اطلب على واتساب" if "واتساب" in topic or "توصيل" in topic else "تواصل معانا"}


# --------------------------------------------------------------------- CSS
CSS = """
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;padding:0}
body{font-family:'Cairo','Tajawal',system-ui,-apple-system,"Segoe UI",Tahoma,Arial,sans-serif;
background:var(--bg);color:var(--ink);line-height:1.55;font-size:16px;
padding-bottom:84px;transition:background .2s,color .2s}
:root{--bg:#f4f6fb;--card:#fff;--ink:#141821;--mut:#6b7280;--line:#e6e9f2;
--acc:#5b5bd6;--acc2:#0ea5a5;--ok:#12a150;--warn:#d97706;--rad:16px;
--shadow:0 2px 14px rgba(20,24,33,.07)}
[data-theme=dark]{--bg:#0d1017;--card:#161b26;--ink:#eef1f8;--mut:#9aa4b8;--line:#232a38;
--acc:#8b8bff;--acc2:#2dd4bf;--ok:#34d399;--warn:#fbbf24;--shadow:0 2px 16px rgba(0,0,0,.45)}
[data-theme=brand]{--bg:#0f172e;--card:#182444;--ink:#f2f6ff;--mut:#a8b6d6;--line:#26355c;
--acc:#f6c445;--acc2:#4ade80;--ok:#4ade80;--warn:#fbbf24;--shadow:0 4px 18px rgba(0,0,0,.4)}
a{color:var(--acc)}
.top{position:sticky;top:0;z-index:20;background:var(--card);border-bottom:1px solid var(--line);
padding:12px 16px;display:flex;align-items:center;gap:10px;backdrop-filter:blur(8px)}
.top .logo{width:38px;height:38px;border-radius:12px;background:linear-gradient(135deg,var(--acc),var(--acc2));
color:#fff;display:grid;place-items:center;font-size:19px;font-weight:700;flex:0 0 auto}
.top h1{font-size:19px;margin:0;font-weight:900;letter-spacing:-.3px}
.top p{margin:1px 0 0;font-size:12px;color:var(--mut)}
.wrap{max-width:760px;margin:0 auto;padding:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--rad);
padding:14px;box-shadow:var(--shadow);margin-bottom:12px}
.kpis{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:12px}
.kpirow{display:flex;background:var(--card);border:1px solid var(--line);border-radius:var(--rad);
padding:12px 8px;margin-bottom:12px;box-shadow:var(--shadow)}
.kpirow>div{flex:1;text-align:center;min-width:0}
.kpirow>div+div{border-inline-start:1px solid var(--line)}
.kpirow b{display:block;font-size:19px;line-height:1.25;font-weight:900}
.kpirow span{font-size:11px;color:var(--mut)}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:var(--rad);padding:12px;text-align:center}
.kpi b{display:block;font-size:22px;line-height:1.2}
.kpi span{font-size:11px;color:var(--mut)}
h2{font-size:15px;margin:0 0 10px;font-weight:800}
h3{font-size:14px;margin:0 0 6px}
.mut{color:var(--mut);font-size:13px}
.item{border:1px solid var(--line);border-radius:14px;padding:12px;margin-bottom:9px;background:var(--card);
display:flex;gap:10px;align-items:flex-start}
.item .body{flex:1;min-width:0}
.item .t{font-weight:700;font-size:15px;word-break:break-word}
.item .m{font-size:12px;color:var(--mut);margin-top:2px;word-break:break-word}
.item.done .t{text-decoration:line-through;opacity:.55}
.item .acts{display:flex;gap:6px;flex:0 0 auto}
.iconbtn{border:1px solid var(--line);background:transparent;color:var(--ink);border-radius:10px;
width:34px;height:34px;font-size:15px;cursor:pointer;display:grid;place-items:center}
.iconbtn:hover{border-color:var(--acc)}
.chk{width:26px;height:26px;border-radius:9px;border:2px solid var(--line);background:transparent;
cursor:pointer;flex:0 0 auto;display:grid;place-items:center;color:transparent;font-size:14px}
.chk.on{background:var(--ok);border-color:var(--ok);color:#fff}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;border:0;cursor:pointer;
background:var(--acc);color:#fff;font:inherit;font-weight:700;padding:12px 18px;border-radius:13px;width:100%}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--line)}
.btn.sm{padding:9px 13px;width:auto;font-size:14px;border-radius:11px}
.btn:active{transform:scale(.985)}
.field{margin-bottom:12px}
.field label{display:block;font-size:13px;font-weight:700;margin-bottom:6px}
.field input,.field select,.field textarea{width:100%;padding:12px;border-radius:12px;font:inherit;
background:var(--bg);color:var(--ink);border:1px solid var(--line)}
.field input:focus,.field select:focus,.field textarea:focus{outline:2px solid var(--acc);outline-offset:1px}
.field.bad input,.field.bad select{border-color:#ef4444}
.field textarea{min-height:90px;resize:vertical}
.chips{display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px}
.chip{border:1px solid var(--line);background:transparent;color:var(--ink);border-radius:999px;
padding:7px 13px;font:inherit;font-size:13px;cursor:pointer}
.chip.on{background:var(--acc);border-color:var(--acc);color:#fff;font-weight:700}
.search{width:100%;padding:11px 13px;border-radius:12px;border:1px solid var(--line);
background:var(--card);color:var(--ink);font:inherit;margin-bottom:10px}
.tabs{position:fixed;bottom:0;left:0;right:0;z-index:30;display:flex;background:var(--card);
border-top:1px solid var(--line);padding:6px 4px calc(6px + env(safe-area-inset-bottom))}
.tabs button{flex:1;background:none;border:0;color:var(--mut);font:inherit;font-size:11px;
padding:6px 2px;cursor:pointer;display:grid;gap:2px;justify-items:center;font-weight:600}
.tabs button i{font-style:normal;font-size:17px;line-height:1}
.tabs button.on{color:var(--acc)}
.empty{text-align:center;color:var(--mut);padding:26px 10px;font-size:14px}
.bar{height:9px;border-radius:99px;background:var(--line);overflow:hidden;margin-top:5px}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--acc),var(--acc2))}
.toast{position:fixed;left:50%;transform:translateX(-50%);bottom:96px;background:#111827;color:#fff;
padding:10px 16px;border-radius:12px;font-size:13px;opacity:0;pointer-events:none;transition:opacity .2s;z-index:60}
.toast.on{opacity:1}
.gate{position:fixed;inset:0;z-index:100;background:var(--bg);display:grid;place-items:center;padding:22px}
.gate .card{max-width:380px;width:100%}
.cartline{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:9px 0;
border-bottom:1px solid var(--line);font-size:14px}
.pill{font-size:11px;padding:3px 9px;border-radius:99px;background:var(--bg);border:1px solid var(--line);color:var(--mut)}
.pill.ok{color:var(--ok);border-color:var(--ok)}
.pill.warn{color:var(--warn);border-color:var(--warn)}
.hero{padding:26px 0 18px;text-align:center}
.hero h1{font-size:26px;margin:0 0 8px;line-height:1.25;letter-spacing:-.4px}
.hero p{color:var(--mut);margin:0 auto 16px;max-width:520px}
.grid2{display:grid;gap:10px;grid-template-columns:1fr 1fr}
.grid3{display:grid;gap:10px;grid-template-columns:repeat(3,1fr)}
@media(max-width:520px){.grid3{grid-template-columns:1fr}}
.prod{border:1px solid var(--line);border-radius:14px;padding:12px;background:var(--card)}
.prod .p{font-weight:800;color:var(--acc);margin-top:6px}
.nav{display:flex;gap:14px;justify-content:center;flex-wrap:wrap;padding:10px 0 0;font-size:13px}
.nav a{color:var(--mut);text-decoration:none;font-weight:600}
.nav a:hover{color:var(--acc)}
footer{border-top:1px solid var(--line);margin-top:26px;padding:18px 0;text-align:center;color:var(--mut);font-size:12px}
@media(min-width:720px){body{padding-bottom:24px}.tabs{position:sticky;top:63px;bottom:auto;
border-top:0;border-bottom:1px solid var(--line);border-radius:0;max-width:760px;margin:0 auto}}
"""


# ---------------------------------------------------------------------- JS
JS_APP = r"""
var CFG=__CFG__;var L=CFG.lang,S=null,F=CFG.fields;
function $(s,r){return (r||document).querySelector(s)}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function K(){return 'zk_'+CFG.slug}
function load(){try{S=JSON.parse(localStorage.getItem(K())||'null')}catch(e){S=null}
 if(!S||typeof S!=='object'||!S.recs){S={recs:(CFG.seed||[]).slice(),orders:[],cart:{},settings:{theme:CFG.theme},pass:'',at:Date.now()};save()}
 if(!S.orders)S.orders=[];if(!S.cart)S.cart={};if(!S.settings)S.settings={};
 (S.recs||[]).forEach(function(r){if(!r.id)r.id=uid()});save();return S}
function save(){try{localStorage.setItem(K(),JSON.stringify(S))}catch(e){}}
function api(method,body){try{return fetch('/a/'+CFG.slug+'/rows',{method:method,headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):null}).then(function(r){return r.json().then(function(d){return {code:r.status,d:d||{}}})}).catch(function(){return {code:0,d:{}}})}catch(e){return {then:function(f){return f({code:0,d:{}})}}}}
function pushRows(){return api('POST',{rows:S.recs})}
function todayISO(){var d=new Date();return d.getFullYear()+'-'+('0'+(d.getMonth()+1)).slice(-2)+'-'+('0'+d.getDate()).slice(-2)}
function todayCount(){var t=todayISO();return (S.recs||[]).filter(function(r){return String(r.date||'')===t}).length}
function syncNow(){api('GET').then(function(res){var rows=res.d&&res.d.rows;
 if(rows&&rows.length){S.recs=rows;save();renderTabs();
  var cur=(document.querySelector('.tabs button.on')||{}).dataset;go((cur&&cur.go)||'home')}})}
function fmt(n){var v=Number(n||0);try{return v.toLocaleString(L==='en'?'en-US':'ar-EG')}catch(e){return String(v)}}
function money(n){if(n===''||n==null)return '';var v=Number(n);if(!isFinite(v))return '';return fmt(v)+' '+CFG.cur}
function lbl(f){return L==='en'?f.en:f.ar}
function optLabel(f,v){for(var i=0;i<f.opts.length;i++){if(f.opts[i][2]===v){return L==='en'?f.opts[i][1]:f.opts[i][0]}}return v||''}
function T(k){var p=CFG.str[k]||[k,k];return L==='en'?p[1]:p[0]}
function toast(m){var t=$('#toast');t.textContent=m;t.classList.add('on');clearTimeout(window._tt);window._tt=setTimeout(function(){t.classList.remove('on')},1900)}
function uid(){return Date.now().toString(36)+Math.random().toString(36).slice(2,6)}
function fieldDef(k){for(var i=0;i<F.length;i++){if(F[i].k===k)return F[i]}return null}
function recLine(r){var out=[],f,val;
 for(var i=0;i<F.length;i++){f=F[i];if(f.k==='title'||f.k==='name'||f.k==='front'||f.k==='body'||f.k==='note'||f.k==='desc')continue;
  val=r[f.k];if(val===''||val==null)continue;
  if(f.t==='select')val=optLabel(f,val);else if(f.money)val=money(val);else if(f.t==='check')val=val?T('done'):'';
  if(val)out.push(val)}
 return out.join(' · ')}
function primary(r){return r.title||r.name||r.front||r.product||'—'}
function moneyField(){for(var i=0;i<F.length;i++){if(F[i].money)return F[i]}return null}
function sumRecs(list){var mf=moneyField();if(!mf)return 0;var s=0;for(var i=0;i<list.length;i++){s+=Number(list[i][mf.k]||0)}return s}
function doneCount(list){var n=0;for(var i=0;i<list.length;i++){var r=list[i];if(r.done||r.status==='done')n++}return n}

function itemHTML(r,idx){
 var acts='<div class="acts"><button class="iconbtn" data-edit="'+r.id+'" aria-label="edit">✏️</button>'+
   '<button class="iconbtn" data-del="'+r.id+'" aria-label="del">🗑</button></div>';
 var chk='';
 if(F.some(function(f){return f.t==='check'})||fieldDef('status')){
  var on=(r.done||r.status==='done')?' on':'';
  chk='<button class="chk'+on+'" data-tog="'+r.id+'" aria-label="done">✓</button>'}
 return '<div class="item'+(r.done?' done':'')+'">'+chk+'<div class="body"><div class="t">'+esc(primary(r))+'</div>'+
   (recLine(r)?'<div class="m">'+esc(recLine(r))+'</div>':'')+'</div>'+acts+'</div>'}

function viewHome(){
 var mf=moneyField(),kpi3=mf?money(sumRecs(S.recs)):doneCount(S.recs)+'/'+S.recs.length;
 var h='';
 if(CFG.offer){h+='<div class="card" style="background:linear-gradient(135deg,var(--acc),var(--acc2));color:#fff;border:0">'+
  '<div style="font-size:13px;opacity:.9">'+esc(CFG.title)+'</div>'+
  '<div style="font-size:17px;font-weight:800;margin:6px 0 12px;line-height:1.5">'+esc(CFG.offer)+'</div>'+
  '<button class="btn" style="background:#fff;color:var(--acc);font-weight:800" data-go="add">'+T('add')+'</button></div>'}
 var kp=[];
 kp.push('<div><b>'+fmt(S.recs.length)+'</b><span>'+T('count')+'</span></div>');
 var tot=mf?sumRecs(S.recs):0;
 if(mf&&tot>0)kp.push('<div><b>'+money(tot)+'</b><span>'+T('total')+'</span></div>');
 else if(!mf&&S.recs.length)kp.push('<div><b>'+fmt(todayCount())+'</b><span>النهاردة</span></div>');
 if(S.orders.length)kp.push('<div><b>'+fmt(S.orders.length)+'</b><span>'+T('orders')+'</span></div>');
 h+='<div class="kpirow">'+kp.join('')+'</div>';
 h+='<div class="card"><h2>'+T('recent')+'</h2>'+(S.recs.length?S.recs.slice(-4).reverse().map(function(r){return itemHTML(r)}).join(''):'<div class="empty">'+T('empty')+'</div>')+'</div>';
 $('#v-home').innerHTML=h}

function viewList(){
 var sel=fieldDef('cat')||fieldDef('status')||fieldDef('prio')||fieldDef('tag')||fieldDef('service');
 var chips='<button class="chip on" data-f="">'+T('all')+'</button>';
 if(sel){sel.opts.forEach(function(o){chips+='<button class="chip" data-f="'+o[2]+'">'+esc(L==='en'?o[1]:o[0])+'</button>'})}
 var q=(window._q||'').toLowerCase();
 var list=S.recs.filter(function(r){
   var okf=!window._f||r[sel?sel.k:'']===window._f;
   var okq=!q||JSON.stringify(r).toLowerCase().indexOf(q)>=0;return okf&&okq});
 $('#v-list').innerHTML='<input class="search" id="q" placeholder="'+T('search')+'" value="'+esc(window._q||'')+'">'+
  '<div class="chips">'+chips+'</div>'+
  (list.length?list.map(function(r){return itemHTML(r)}).join(''):'<div class="empty">'+T('empty')+'</div>');
 var qq=$('#q');if(qq){qq.oninput=function(){window._q=this.value;var p=this.selectionStart;viewList();var n=$('#q');if(n){n.focus();try{n.setSelectionRange(p,p)}catch(e){}}}}}

function fieldHTML(f,r){
 var v=r?r[f.k]:'';var id='f_'+f.k;var out='<div class="field" data-k="'+f.k+'"><label for="'+id+'">'+esc(lbl(f))+(f.req?' *':'')+'</label>';
 if(f.t==='select'){out+='<select id="'+id+'">';out+='<option value="">—</option>';
  f.opts.forEach(function(o){out+='<option value="'+o[2]+'"'+(v===o[2]?' selected':'')+'>'+esc(L==='en'?o[1]:o[0])+'</option>'});out+='</select>'}
 else if(f.t==='long'){out+='<textarea id="'+id+'">'+esc(v||'')+'</textarea>'}
 else if(f.t==='check'){out='<div class="field" data-k="'+f.k+'"><label><input type="checkbox" id="'+id+'" style="width:auto;margin-inline-end:8px"'+(v?' checked':'')+'> '+esc(lbl(f))+'</label></div>';return out}
 else{var t=f.t==='number'?'number':(f.t==='date'?'date':(f.t==='time'?'time':(f.t==='tel'?'tel':'text')));
  out+='<input id="'+id+'" type="'+t+'" value="'+esc(v==null?'':v)+'"'+(f.t==='number'?' inputmode="decimal"':'')+'>'}
 return out+'</div>'}

function viewForm(editId){
 var r=editId?S.recs.filter(function(x){return x.id===editId})[0]:null;
 $('#v-add').innerHTML='<div class="card"><h2>'+(r?T('edit'):T('add'))+'</h2>'+F.map(function(f){return fieldHTML(f,r)}).join('')+
  '<button class="btn" id="saveBtn">'+T('save')+'</button>'+
  (r?'<button class="btn ghost sm" style="margin-top:8px" data-go="list">'+T('cancel')+'</button>':'')+'</div>';
 $('#saveBtn').onclick=function(){submitRec(r?r.id:null)}}

function submitRec(id){
 var rec=id?S.recs.filter(function(x){return x.id===id})[0]:{id:uid(),at:Date.now()};var bad=null;
 F.forEach(function(f){var inp=$('#f_'+f.k);if(!inp)return;var box=inp.closest('.field');
  var val=f.t==='check'?(inp.checked?1:0):inp.value;
  if(f.req&&(val===''||val==null)){if(box)box.classList.add('bad');if(!bad)bad=f}
  else{if(box)box.classList.remove('bad')}
  rec[f.k]=val});
 if(bad){toast(T('required')+lbl(bad));return false}
 if(id){S.recs=S.recs.map(function(x){return x.id===id?rec:x});save();pushRows();toast(T('saved'));go('list');return true}
 api('POST',{add:rec}).then(function(res){
  if(res.code===409){toast('الموعد ده محجوز — اختار وقت تاني');return}
  if(res.d&&res.d.rows&&res.d.rows.length){S.recs=res.d.rows;save();toast(T('saved'));go('list')}
  else{S.recs.push(rec);save();toast(T('saved'));go('list')}});
 return true}

function viewStats(){
 var h='<div class="card"><h2>'+T('stats')+'</h2>';
 var mf=moneyField();
 var nSlot=S.recs.filter(function(r){return r.date&&r.time}).length;
 h+='<div class="kpis"><div class="kpi"><b>'+fmt(S.recs.length)+'</b><span>'+T('count')+'</span></div>'+
  '<div class="kpi"><b>'+fmt(todayCount())+'</b><span>النهاردة</span></div>'+
  (mf?'<div class="kpi"><b>'+money(sumRecs(S.recs))+'</b><span>'+T('sum')+'</span></div>'
     :'<div class="kpi"><b>'+fmt(nSlot)+'</b><span>مواعيد محجوزة</span></div>')+'</div>';
 ['status','cat','prio','tag','service'].forEach(function(k){var f=fieldDef(k);if(!f)return;
  var counts={};S.recs.forEach(function(r){var v=r[k];if(v)counts[v]=(counts[v]||0)+1});
  var total=S.recs.length||1;
  h+='<h3 style="margin-top:12px">'+T('by')+' '+esc(lbl(f))+'</h3>';
  f.opts.forEach(function(o){var n=counts[o[2]]||0;if(!n)return;
   h+='<div style="margin-bottom:8px"><div class="mut" style="display:flex;justify-content:space-between"><span>'+esc(L==='en'?o[1]:o[0])+'</span><span>'+fmt(n)+'</span></div><div class="bar"><i style="width:'+Math.round(n/total*100)+'%"></i></div></div>'})});
 h+='</div>';$('#v-stats').innerHTML=h}

function viewSettings(){
 var h='<div class="card"><h2>'+T('settings')+'</h2>';
 h+='<h3>'+T('theme')+'</h3><div class="chips">'+['light','dark','brand'].map(function(t){
  return '<button class="chip'+((S.settings.theme||CFG.theme)===t?' on':'')+'" data-theme-pick="'+t+'">'+t+'</button>'}).join('')+'</div>';
 if(CFG.lang==='both'){h+='<h3>'+T('lang')+'</h3><div class="chips">'+['ar','en'].map(function(t){
  return '<button class="chip'+(L===t?' on':'')+'" data-lang="'+t+'">'+(t==='ar'?'عربي':'English')+'</button>'}).join('')+'</div>'}
 h+='<button class="btn ghost" id="expBtn" style="margin-top:8px">'+T('export')+'</button>';
 h+='<button class="btn ghost" id="resBtn" style="margin-top:8px">'+T('reset')+'</button>';
 if(CFG.login){h+='<button class="btn ghost" id="outBtn" style="margin-top:8px">'+T('logout')+'</button>'}
 h+='</div>';$('#v-settings').innerHTML=h;
 $('#expBtn').onclick=function(){try{var b=new Blob([JSON.stringify(S,null,1)],{type:'application/json'});
  var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=CFG.slug+'.json';a.click()}catch(e){}};
 $('#resBtn').onclick=function(){if(!window.confirm(T('reset')+'?'))return;
  S={recs:(CFG.seed||[]).slice(),orders:[],cart:{},settings:{theme:CFG.theme},pass:'',at:Date.now()};save();location.reload()};
 if(CFG.login&&$('#outBtn')){$('#outBtn').onclick=function(){S.logged=0;save();gateShow()}}}

function viewCart(){
 var mf=moneyField();if(!mf){return}
 var items=S.recs.filter(function(r){return r[mf.k]});
 var h='<div class="card"><h2>'+T('cart')+'</h2>';
 if(!items.length){h+='<div class="empty">'+T('empty_cart')+'</div>'}
 items.forEach(function(r){var n=S.cart[r.id]||0;
  h+='<div class="cartline"><div><b>'+esc(primary(r))+'</b><div class="mut">'+money(r[mf.k])+'</div></div>'+
   '<div style="display:flex;gap:6px;align-items:center"><button class="iconbtn" data-dec="'+r.id+'">−</button>'+
   '<b>'+n+'</b><button class="iconbtn" data-inc="'+r.id+'">+</button></div></div>'});
 var tot=0;items.forEach(function(r){tot+=Number(r[mf.k]||0)*(S.cart[r.id]||0)});
 h+='<div class="cartline" style="border:0;font-size:16px"><b>'+T('total_price')+'</b><b>'+money(tot)+'</b></div>';
 h+='<div class="field"><label>'+T('name')+'</label><input id="oname"></div>'+
    '<div class="field"><label>'+T('phone')+'</label><input id="ophone" type="tel"></div>'+
    '<div class="field"><label>'+T('address')+'</label><input id="oaddr"></div>'+
    '<button class="btn" id="orderBtn">'+T('checkout')+'</button></div>';
 if(S.orders.length){h+='<div class="card"><h2>'+T('orders')+'</h2>';S.orders.slice().reverse().forEach(function(o){
  h+='<div class="item"><div class="body"><div class="t">'+esc(T('order_no')+' '+o.no)+'</div><div class="m">'+esc(o.line)+'</div></div></div>'});
  h+='<button class="btn ghost" id="copyBtn">'+T('copy')+'</button></div>'}
 $('#v-cart').innerHTML=h;
 items.forEach(function(r){var inc=$('[data-inc="'+r.id+'"]'),dec=$('[data-dec="'+r.id+'"]');
  if(inc)inc.onclick=function(){S.cart[r.id]=(S.cart[r.id]||0)+1;save();viewCart()};
  if(dec)dec.onclick=function(){S.cart[r.id]=Math.max(0,(S.cart[r.id]||0)-1);save();viewCart()}});
 if($('#orderBtn'))$('#orderBtn').onclick=function(){
  var n=$('#oname').value.trim(),p=$('#ophone').value.trim(),a=$('#oaddr').value.trim();
  if(!n){toast(T('required')+T('name'));return}
  var lines=[];items.forEach(function(r){var q=S.cart[r.id]||0;if(q)lines.push(primary(r)+' × '+q+' = '+money(Number(r[mf.k])*q))});
  if(!lines.length){toast(T('empty_cart'));return}
  var o={id:uid(),no:'# '+String(1000+S.orders.length+1),name:n,phone:p,addr:a,line:lines.join(' | '),total:tot,at:Date.now()};
  S.orders.push(o);S.cart={};save();toast(T('thanks'));viewCart()};
 if($('#copyBtn'))$('#copyBtn').onclick=function(){var o=S.orders[S.orders.length-1];
  var txt=T('order_no')+' '+o.no+'\n'+o.line+'\n'+T('total_price')+': '+money(o.total)+'\n'+T('name')+': '+o.name+' '+o.phone;
  try{navigator.clipboard.writeText(txt);toast(T('copied'))}catch(e){}}}

function renderTabs(){
 var icons={home:'⌂',list:'☰',add:'＋',stats:'▤',settings:'⚙',cart:'🛒',about:'ⓘ'};
 var names={home:'home',list:'list',add:'add',stats:'stats',settings:'settings',cart:'cart',about:'features'};
 $('#tabs').innerHTML=CFG.tabs.map(function(t){
  return '<button data-go="'+t+'"><i>'+icons[t]+'</i>'+esc(T(names[t]||t))+'</button>'}).join('');
 document.querySelectorAll('#tabs button').forEach(function(b){b.onclick=function(){go(b.dataset.go)}})}

function go(name){
 CFG.tabs.forEach(function(t){var v=$('#v-'+t);if(v)v.hidden=(t!==name)});
 document.querySelectorAll('#tabs button').forEach(function(b){b.classList.toggle('on',b.dataset.go===name)});
 if(name==='home')viewHome();if(name==='list')viewList();if(name==='add')viewForm(null);
 if(name==='stats')viewStats();if(name==='settings')viewSettings();if(name==='cart')viewCart();
 if(name==='about')viewAbout();window.scrollTo(0,0);window._view=name}

function viewAbout(){
 $('#v-about').innerHTML='<div class="card"><h2>'+esc(CFG.title)+'</h2><p class="mut">'+esc(CFG.sub)+'</p>'+
  '<h3 style="margin-top:14px">'+T('features')+'</h3><ul class="mut" style="padding-inline-start:18px;margin:0">'+
  CFG.faq.map(function(x){return '<li>'+esc(x)+'</li>'}).join('')+'</ul></div>'}

function selfTest(){
 var fails=[],notes=[];
 function ok(c,m){if(!c)fails.push(m)}
 try{
  CFG.tabs.forEach(function(t){
   try{go(t)}catch(e){fails.push('tab '+t+': '+e.message);return}
   var v=$('#v-'+t);
   ok(!!v,'view missing '+t);
   if(v){ok(!v.hidden,'hidden '+t);ok(v.innerHTML.length>60,'empty '+t)}
  });
  var txt=document.body.innerText||'';
  ['NaN','undefined','null','ليس رقمًا','[object'].forEach(function(w){
   ok(txt.indexOf(w)<0,'forbidden text: '+w)});
  ok(Array.isArray(S.recs),'recs not array');
  notes.push('records='+S.recs.length);
  var before=S.recs.length, probe={id:uid(),at:Date.now()};
  F.forEach(function(f){if(f.req){probe[f.k]=f.t==='number'?1:(f.opts&&f.opts[0]?f.opts[0][2]:'اختبار')}});
  S.recs.push(probe);save();
  var raw=null;try{raw=localStorage.getItem('zk_'+CFG.slug)}catch(e){}
  ok(!!raw,'localStorage save failed');
  S.recs=S.recs.filter(function(x){return x.id!==probe.id});save();
  ok(S.recs.length===before,'record add/remove failed');
  go('home');
  CFG.seed.slice(0,3).forEach(function(row){
   var name=row.title||row.name||row.front||'';
   if(name)ok((document.body.innerText||'').indexOf(name)>=0,'seed not rendered: '+name)});
  F.forEach(function(f){ok(!!f.ar,'field without arabic label: '+f.k)});
 }catch(e){fails.push('crash: '+e.message)}
 document.title=(fails.length?'SELFTEST:FAIL ':'SELFTEST:PASS ')+fails.join(' | ')+' ['+notes.join(',')+']';
 var d=document.createElement('div');d.id='selftest';d.textContent=document.title;
 d.style.cssText='position:fixed;bottom:0;left:0;font-size:9px;opacity:.01';document.body.appendChild(d)}

function bind(){
 document.addEventListener('click',function(e){
  var t=e.target.closest?e.target.closest('[data-go],[data-edit],[data-del],[data-tog],[data-theme-pick],[data-lang],[data-f],[data-flip]'):null;
  if(!t)return;
  if(t.dataset.go){go(t.dataset.go);return}
  if(t.dataset.edit){viewForm(t.dataset.edit);go('add');return}
  if(t.dataset.del){if(!window.confirm(T('del')+'?'))return;S.recs=S.recs.filter(function(x){return x.id!==t.dataset.del});save();toast(T('deleted'));go(window._view==='list'?'list':'home');return}
  if(t.dataset.tog){S.recs=S.recs.map(function(x){if(x.id!==t.dataset.tog)return x;
    if('done' in x||fieldDef('done')){x.done=x.done?0:1}else{x.status=(x.status==='done'?'new':'done')}return x});
   save();go(window._view==='list'?'list':'home');return}
  if(t.dataset.themePick){S.settings.theme=t.dataset.themePick;document.body.dataset.theme=t.dataset.themePick;save();viewSettings();return}
  if(t.dataset.lang){L=t.dataset.lang;S.settings.lang=L;save();document.documentElement.lang=L;document.documentElement.dir=(L==='ar'?'rtl':'ltr');
   CFG.str=CFG.str;renderTabs();go(window._view||'home');return}
  if(t.dataset.f!==undefined){window._f=t.dataset.f;document.querySelectorAll('[data-f]').forEach(function(c){c.classList.toggle('on',c.dataset.f===t.dataset.f)});viewList();return}
 })}

function gateShow(){
 if(!CFG.login){return}
 var g=$('#gate');g.style.display='grid';
 var html='';
 if(!S.pass){html='<div class="card"><h2>'+esc(CFG.title)+'</h2><p class="mut">'+T('pass_set')+'</p>'+
  '<div class="field"><input id="p1" type="password" inputmode="text"></div>'+
  '<div class="field"><input id="p2" type="password" inputmode="text"></div>'+
  '<button class="btn" id="pSet">'+T('save')+'</button></div>'}
 else{html='<div class="card"><h2>'+esc(CFG.title)+'</h2><p class="mut">'+T('pass_enter')+'</p>'+
  '<div class="field"><input id="p1" type="password"></div>'+
  '<button class="btn" id="pGo">'+T('login')+'</button>'+
  '<p class="mut" style="margin-top:10px">'+T('pass_forgot')+'</p></div>'}
 g.innerHTML=html;
 if($('#pSet'))$('#pSet').onclick=function(){var a=$('#p1').value,b=$('#p2').value;
  if(a.length<4){toast(T('pass_set'));return}if(a!==b){toast(T('pass_wrong'));return}
  S.pass=btoa(a);S.logged=1;save();g.style.display='none'};
 if($('#pGo'))$('#pGo').onclick=function(){if(btoa($('#p1').value)===S.pass){S.logged=1;save();g.style.display='none'}
  else{toast(T('pass_wrong'))}}}

function boot(){
 load();L=(S.settings.lang==='en'||S.settings.lang==='ar')?S.settings.lang:CFG.lang;
 document.documentElement.lang=L;document.documentElement.dir=(L==='ar'?'rtl':'ltr');
 document.body.dataset.theme=S.settings.theme||CFG.theme;
 bind();renderTabs();go('home');setTimeout(syncNow,60);
if(location.search.indexOf('selftest')>=0){setTimeout(selfTest,80)}
 if(CFG.login&&!S.logged){gateShow()}}
window.ZK={state:function(){return S},add:submitRec,go:go,save:save,cfg:CFG,reset:function(){localStorage.removeItem(K())}};
if(document.readyState!=='loading')boot();else document.addEventListener('DOMContentLoaded',boot);
"""


_STR_KEYS = ["add", "edit", "del", "save", "cancel", "search", "all", "home", "list", "stats",
             "settings", "empty", "required", "saved", "deleted", "total", "count", "theme",
             "light", "dark", "lang", "reset", "export", "logout", "login", "pass_set",
             "pass_enter", "pass_wrong", "pass_forgot", "cart", "checkout", "orders", "name",
             "phone", "address", "thanks", "copied", "copy", "done", "progress", "recent",
             "no_orders", "price", "qty", "order_no", "total_price", "contact", "send", "sent",
             "message", "features", "pricing", "faq", "start", "sections", "clients_say",
             "empty_cart", "add_cart", "in_cart", "sum", "avg", "by", "flip", "prev", "next", "of"]


def _page(spec: dict, body: str, script: str, extra_css: str = "") -> str:
    lang = "en" if spec.get("base") == "en" else "ar"
    direction = "ltr" if lang == "en" else "rtl"
    return (
        '<!doctype html><html lang="%s" dir="%s"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        '<meta name="theme-color" content="#5b5bd6">'
        '<meta name="robots" content="noindex">'
        '%s<title>%s</title><style>%s%s%s</style></head><body data-theme="%s">%s'
        '<div class="toast" id="toast"></div><script>%s</script></body></html>'
        % (lang, direction, FONT_LINK, _html.escape(spec["title"]), CSS,
           palette_css(spec.get("palette") or "indigo"), extra_css,
           spec.get("theme") or "light", body, script)
    )


def _cfg(spec: dict) -> dict:
    return {
        "slug": spec["slug"], "title": spec["title"], "sub": spec["sub"],
        "lang": spec["lang"] if spec["lang"] in ("ar", "en") else "ar",
        "theme": spec.get("theme") or "light", "login": bool(spec.get("login")),
        "fields": spec["fields"], "seed": spec["seed"], "tabs": spec["tabs"],
        "cur": "ج.م" if spec.get("base") != "en" else "EGP",
        "str": {k: list(_S[k]) for k in _STR_KEYS if k in _S},
        "offer": (spec.get("content") or {}).get("offer") or "",
        "faq": _faq(spec),
        "user": (spec.get("topic") or "")[:80],
    }


def _faq(spec: dict) -> list:
    ar = ["بياناتك محفوظة على جهازك، وتقدر تنزّل نسخة في أي وقت.",
          "شغّال على الموبايل والكمبيوتر، ويفتح من أي متصفح.",
          "كل تعديل بيتحفظ لوحده — مفيش زرار حفظ زيادة."]
    en = ["Your data stays on your device — export a copy any time.",
          "Works on phone and desktop in any browser.",
          "Every change is saved automatically."]
    return en if spec.get("base") == "en" else ar


def build_app(spec: dict) -> str:
    cfg = _cfg(spec)
    views = "".join('<section id="v-%s" class="view" hidden></section>' % t
                    for t in ("home", "list", "add", "stats", "settings", "cart", "about"))
    body = (
        '<div class="gate" id="gate" style="display:none"></div>'
        '<header class="top"><div class="logo">%s</div><div><h1>%s</h1><p>%s</p></div></header>'
        '<main class="wrap">%s</main>'
        '<nav class="tabs" id="tabs"></nav>'
        % (_html.escape(spec.get("icon") or "◆"), _html.escape(spec["title"]),
           _html.escape(spec["sub"]), views)
    )
    script = JS_APP.replace("__CFG__", json.dumps(cfg, ensure_ascii=False))
    return _page(spec, body, script)


JS_SITE = r"""
var CFG=__CFG__;var L=CFG.lang;
function $(s,r){return (r||document).querySelector(s)}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]})}
function T(k){var p=CFG.str[k]||[k,k];return L==='en'?p[1]:p[0]}
function toast(m){var t=$('#toast');t.textContent=m;t.classList.add('on');clearTimeout(window._tt);window._tt=setTimeout(function(){t.classList.remove('on')},1900)}
function save(){try{localStorage.setItem('zk_'+CFG.slug,JSON.stringify(window._msg||[]))}catch(e){}}
document.addEventListener('click',function(e){
 var a=e.target.closest?e.target.closest('[data-scroll]'):null;if(a){e.preventDefault();var t=$(a.dataset.scroll);if(t)t.scrollIntoView({behavior:'smooth'});return}
 var th=e.target.closest?e.target.closest('[data-theme-pick]'):null;
 if(th){document.body.dataset.theme=th.dataset.themePick;try{localStorage.setItem('zk_'+CFG.slug+'_theme',th.dataset.themePick)}catch(err){}return}
 var s=e.target.closest?e.target.closest('#sendBtn'):null;
 if(s){var n=$('#cname'),m=$('#cmsg');if(!n.value.trim()){toast(T('required')+T('name'));return}
  if(!m.value.trim()){toast(T('required')+T('message'));return}
  window._msg=window._msg||[];window._msg.push({n:n.value,m:m.value,at:Date.now()});save();
  n.value='';m.value='';toast(T('sent'));return}});
try{var th0=localStorage.getItem('zk_'+CFG.slug+'_theme');if(th0)document.body.dataset.theme=th0}catch(e){}
if(location.search.indexOf('selftest')>=0){setTimeout(function(){
 var fails=[];function ok(c,m){if(!c)fails.push(m)}
 var txt=document.body.innerText||'';
 ['NaN','undefined','null','[object'].forEach(function(w){ok(txt.indexOf(w)<0,'text:'+w)});
 ok(document.querySelectorAll('section').length>=3,'sections<3');
 ok(!!document.querySelector('#cname'),'no form');
 ok(!!document.querySelector('#sendBtn'),'no send');
 ok(document.documentElement.dir==='rtl','not rtl');
 ok(txt.length>250,'little text');
 ok(!!document.querySelector('.btn[data-scroll]'),'no cta');
 document.title=(fails.length?'SELFTEST:FAIL ':'SELFTEST:PASS ')+fails.join(' | ');
},80)}
"""


def build_site(spec: dict) -> str:
    """لاندنج من محتوى الوصف: عنوان وهيدلاين وميزات وأسعار بأرقام صاحب الحساب."""
    base = spec.get("base")
    ar = base != "en"
    c = spec.get("content") or fallback_content(spec)
    t = spec["title"]
    hero = c.get("hero") or t
    hero_sub = c.get("hero_sub") or spec.get("sub") or ""
    feats = c.get("features") or []
    items = c.get("items") or []
    about = c.get("about") or ""
    cta = c.get("cta") or ("تواصل معانا" if ar else "Contact us")
    esc = _html.escape
    body = ('<header class="top"><div class="logo">%s</div><div><h1>%s</h1><p>%s</p></div></header>'
            '<main class="wrap">' % (esc(spec.get("icon") or "◆"), esc(t), esc(spec.get("sub") or hero_sub)))
    body += ('<div class="hero"><img src="/a/%s/img/hero.png" alt="%s" '
             'style="width:100%%;max-height:260px;object-fit:cover;border-radius:16px;margin-bottom:14px">'
             '<h1>%s</h1><p>%s</p>'
             '<button class="btn" data-scroll="#contact" style="max-width:280px;margin:14px auto 0">%s</button></div>'
             % (str(spec.get("slug") or ""), esc(hero), esc(hero), esc(hero_sub), esc(cta)))
    if feats:
        body += ('<section style="padding-top:26px"><h2>%s</h2><div class="grid3">%s</div></section>'
                 % (esc((c.get("why") or ("ليه احنا" if ar else "Why us"))),
                    "".join('<div class="card"><h3>%s</h3><p class="mut">%s</p></div>'
                            % (esc(a), esc(b)) for a, b in feats[:3])))
    if items:
        _slug = str(spec.get("slug") or "")
        body += ('<section style="padding-top:26px"><h2>%s</h2><div class="grid3">%s</div></section>'
                 % (esc("الأسعار" if ar else "Prices"),
                    "".join('<div class="card"><img src="/a/%s/img/%d.png" alt="%s" '
                            'style="width:100%%;height:150px;object-fit:cover;border-radius:12px;margin-bottom:10px">'
                            '<h3>%s</h3>'
                            '<p style="font-size:22px;font-weight:900;color:var(--acc);margin:6px 0">%s %s</p>'
                            '<p class="mut">%s</p></div>'
                            % (_slug, _i, esc(i.get("name") or ""),
                               esc(i.get("name") or ""), esc(_ar_num(i.get("price")) if ar else str(i.get("price") or "")),
                               esc("ج.م" if ar else "EGP"), esc(i.get("desc") or ""))
                            for _i, i in enumerate(items[:3]))))
    if about:
        _about_head = ("عن %s" % t) if ar else ("About %s" % t)
        body += ('<section style="padding-top:26px"><h2>%s</h2><div class="card"><p class="mut">%s</p></div></section>'
                 % (esc(_about_head), esc(about)))
    body += ('<section id="contact" style="padding-top:26px"><h2>%s</h2><div class="card">'
             '<div class="field"><label>%s</label><input id="cname"></div>'
             '<div class="field"><label>%s</label><textarea id="cmsg"></textarea></div>'
             '<button class="btn" id="sendBtn">%s</button></div></section>'
             '<footer>%s · 2026</footer></main>'
             % (esc(cta), esc(S("name", "ar" if ar else "en")),
                esc(S("message", "ar" if ar else "en")),
                esc(S("send", "ar" if ar else "en")), esc(t)))
    script = JS_SITE.replace("__CFG__", json.dumps(_cfg(spec), ensure_ascii=False))
    return _page(spec, body, script)


DOC_CSS = """
body{background:#eef0f5;margin:0;padding:24px 12px;font-family:system-ui,Tahoma,Arial,sans-serif}
.sheet{max-width:820px;margin:0 auto;background:#fff;color:#141821;border-radius:10px;
box-shadow:0 6px 30px rgba(15,20,35,.12);padding:52px 56px}
h1{font-size:30px;margin:0 0 6px;line-height:1.3}
.sub{color:#5b6472;margin:0 0 26px;font-size:15px}
h2{font-size:18px;margin:26px 0 8px;padding-top:14px;border-top:1px solid #e6e9f2}
p,li{font-size:15.5px;line-height:1.85;color:#232a36}
ul{padding-inline-start:22px}
.meta{font-size:12px;color:#8a93a3;margin-top:34px;border-top:1px solid #eef0f5;padding-top:12px}
@media print{body{background:#fff;padding:0}.sheet{box-shadow:none;border-radius:0;padding:0}}
"""


def _plain(fragment: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", fragment or "")
    return re.sub(r"\s+", " ", _html.unescape(txt)).strip()


EDIT_COLORS = (("وردي", "#e0729b"), ("بمبي", "#e0729b"), ("أحمر", "#c0392b"), ("احمر", "#c0392b"),
                ("أخضر", "#0d7d76"), ("اخضر", "#0d7d76"), ("أزرق", "#2563eb"), ("ازرق", "#2563eb"),
                ("بنفسجي", "#7c3aed"), ("برتقالي", "#f0a04b"), ("ذهبي", "#c9962b"),
                ("أسود", "#111827"), ("اسود", "#111827"), ("تركواز", "#0ea5a5"),
                ("زيتوني", "#556b2f"), ("موف", "#8b5cf6"), ("كحلي", "#1e293b"),
                ("سماوي", "#0ea5e9"), ("لبني", "#60a5fa"), ("بيج", "#c8a97e"),
                ("رمادي", "#6b7280"), ("أصفر", "#d4a017"), ("اصفر", "#d4a017"),
                ("بني", "#8b5a2b"), ("نبيتي", "#7b1e3b"))


def _quick_edit(page: str, ask: str) -> str:
    """تعديلات شائعة من غير موديل: العنوان واللون. بيرجع HTML جديد أو ""."""
    out = page
    changed = False
    m = re.search(r"(?:العنوان|الاسم|الهيدلاين|التايتل)[^«\"]*[«\"]([^»\"]{2,60})[»\"]", ask)
    if not m:
        m = re.search(r"(?:غيّر|غير|خلي|خلّي)\s+(?:العنوان|الاسم)\s+(?:لـ|ل|إلى|الى)?\s*(.{2,60})", ask)
    if m:
        new_title = m.group(1).strip().strip("«»\"'").strip()[:60]
        if new_title:
            esc = _html.escape(new_title)
            if re.search(r"<title>.*?</title>", out, re.S):
                out = re.sub(r"<title>.*?</title>", "<title>%s</title>" % esc, out, count=1, flags=re.S)
            if re.search(r"<h1[^>]*>.*?</h1>", out, re.S):
                out = re.sub(r"(<h1[^>]*>).*?(</h1>)", r"\1%s\2" % esc, out, count=1, flags=re.S)
            changed = True
    for word, hexv in EDIT_COLORS:
        if word in ask:
            out = re.sub(r"--acc:\s*#[0-9a-fA-F]{3,8}", "--acc: " + hexv, out)
            out = re.sub(r"--acc2:\s*#[0-9a-fA-F]{3,8}", "--acc2: " + hexv, out)
            changed = True
            break
    return out if changed else ""


ARCH_SCENE = {
    "store": "product photography in a small shop, clean bright background",
    "bookings": "welcoming reception area of a small business, natural light",
    "clients": "modern small office desk, natural light, professional",
    "tasks": "clean minimal desk with notebook, soft daylight",
    "notes": "open notebook on a wooden desk, soft daylight",
    "expenses": "small business desk with receipts and calculator, daylight",
    "study": "study desk with books and notes, warm light",
    "generic": "small local business in Egypt, natural light, realistic photo",
}


def site_image(slug: str, name: str) -> str:
    """صورة حقيقية للموقع من مولّد الصور: وصف إنجليزي من المحتوى، وتتخزن بعد أول توليد."""
    safe = re.sub(r"[^a-z0-9]", "", (name or "img").lower())[:24] or "img"
    out = os.path.join("/tmp", "siteimg_%s_%s.jpg"
                       % (re.sub(r"[^a-z0-9]", "", slug.lower())[:24], safe))
    if os.path.exists(out) and os.path.getsize(out) > 5000:
        return out
    # مش موجودة على الديسك (ريستارت)؟ نجيبها من القاعدة
    try:
        import asyncio as _aio  # noqa: PLC0415
        import app as _app  # noqa: PLC0415
        import ai_bot as _ai  # noqa: PLC0415
        _loop = (_app._holder or {}).get("loop")
        if _loop is not None:
            _b64 = _aio.run_coroutine_threadsafe(
                _ai.KeyValue.fetch("builtimg:%s:%s" % (slug, safe)), _loop).result(timeout=30)
            if isinstance(_b64, str) and len(_b64) > 2000:
                import base64 as _b64mod  # noqa: PLC0415
                with open(out, "wb") as fh:
                    fh.write(_b64mod.b64decode(_b64))
                if os.path.getsize(out) > 5000:
                    _note("site image from KV: %s/%s" % (slug, safe))
                    return out
    except Exception as _exc:  # noqa: BLE001
        _note("site image KV read failed %s/%s: %s" % (slug, safe, type(_exc).__name__))
    rec = fetch(slug)
    if not rec or rec is KV_DOWN:
        return ""
    meta = rec.get("meta") or {}
    prompt = str(meta.get("img_prompt") or "").strip()
    if not prompt:
        # مفيش وصف من الموديل: نستخدم سياق النشاط بس، وممنوع وصف عام يجيب شخص
        prompt = ""
    if safe != "hero":
        prompt = prompt + ", close up of one product"
    # سياق إنجليزي ثابت من نوع المشروع عشان الصورة تبقى ليها علاقة دايمًا
    scene = ARCH_SCENE.get(str(meta.get("archetype") or ""),
                           "small local business in Egypt, natural light, realistic photo")
    prompt = (scene + (", " + prompt if prompt else "")).strip(", ")
    _note("site image prompt (%s/%s): %s" % (slug, safe, prompt[:120]))
    try:
        import asyncio  # noqa: PLC0415
        import app as _app  # noqa: PLC0415
        loop = (_app._holder or {}).get("loop")
        ai = (_app._holder or {}).get("ai")
        if loop is None or ai is None:
            return ""
        raw = asyncio.run_coroutine_threadsafe(
            ai.generate_image(prompt), loop).result(timeout=120)
        if not raw or len(raw) < 5000:
            _note("site image empty for %s/%s" % (slug, safe))
            return ""
        with open(out, "wb") as fh:
            fh.write(raw)
        # نسخة صغيرة في القاعدة عشان الصورة تفضل بعد أي ريستارت
        try:
            from PIL import Image as _I2  # noqa: PLC0415
            import io as _io  # noqa: PLC0415
            import base64 as _b64mod  # noqa: PLC0415
            im = _I2.open(out).convert("RGB")
            im.thumbnail((768, 768))
            buf = _io.BytesIO()
            im.save(buf, "JPEG", quality=82, optimize=True)
            data = buf.getvalue()
            if 5000 < len(data) < 400000:
                with open(out, "wb") as fh:
                    fh.write(data)
                import asyncio as _aio  # noqa: PLC0415
                import app as _app  # noqa: PLC0415
                import ai_bot as _ai  # noqa: PLC0415
                _loop = (_app._holder or {}).get("loop")
                if _loop is not None:
                    _aio.run_coroutine_threadsafe(
                        _ai.KeyValue.put("builtimg:%s:%s" % (slug, safe),
                                         _b64mod.b64encode(data).decode()),
                        _loop).result(timeout=30)
                    _note("site image stored in KV: %s/%s %d bytes" % (slug, safe, len(data)))
        except Exception as _exc:  # noqa: BLE001
            _note("site image KV write failed: %s: %s" % (type(_exc).__name__, str(_exc)[:100]))
        return out
    except Exception as exc:  # noqa: BLE001
        _note("site image failed %s/%s: %s: %s" % (slug, safe, type(exc).__name__, str(exc)[:120]))
        return ""


GENERIC_HEADINGS = ("ليه احنا", "من نحن", "خدماتنا", "معلومات عنا", "Why us", "About us",
                    "لماذا تختارنا", "لماذا نحن", "لماذا تختار", "مميزاتنا", "ميزاتنا",
                    "أفضل ما نقدم", "ما نقدمه", "منتجاتنا وخدماتنا")


def quality_issues(spec: dict, html_text: str) -> list[str]:
    """فحص جودة قبل أي «جاهز»: عناصر بأسعار، عنوان قسم بيخص النشاط، وصور كفاية."""
    issues = []
    content = spec.get("content") or {}
    _items = [i for i in (content.get("items") or []) if isinstance(i, dict) and i.get("name")]
    if len(_items) < 2:
        issues.append("few_items")
    if spec.get("intent") != "app":
        priced = [i for i in _items if str(i.get("price") or "").strip() not in ("", "None")]
        if len(priced) < 2:
            issues.append("few_prices")
    heads = [x.strip() for x in re.findall(r"<h2[^>]*>(.*?)</h2>", html_text or "", re.S)]
    plain = [re.sub(r"<[^>]+>", "", h).strip() for h in heads]
    if any(h in GENERIC_HEADINGS for h in plain):
        issues.append("generic_heading")
    if spec.get("intent") != "app" and len(re.findall(r"<img", html_text or "")) < 2:
        issues.append("few_images")
    if not str(content.get("why") or "").strip():
        issues.append("no_why")
    _blob = json.dumps(spec.get("seed") or [], ensure_ascii=False)
    if any(w in _blob for w in _PLACEHOLDER):
        issues.append("placeholder_seed")
    if spec.get("intent") == "app":
        flds = [f for f in (spec.get("fields") or []) if isinstance(f, dict)]
        keys = {f.get("k") for f in flds}
        if (keys <= {"name", "title", "value", "status", "note"}
                or spec.get("archetype") == "generic" or len(flds) < 3):
            issues.append("generic_app")
        if len(spec.get("tabs") or []) < 3:
            issues.append("few_screens")
    return issues


def preview_png(slug: str) -> str:
    """صورة معاينة من بيانات الموقع نفسه: الاسم + اللون + الهيرو + أول ٣ أقسام."""
    rec = fetch(slug)
    if not rec or rec is KV_DOWN:
        return ""
    page = rec.get("html") or ""
    meta = rec.get("meta") or {}
    title = _plain((re.search(r"<title>(.*?)</title>", page, re.S) or [None, ""])[1]) \
        or str(meta.get("title") or slug)
    hero = _plain((re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S) or [None, ""])[1]) or title
    acc = (re.search(r"--acc:\s*(#[0-9a-fA-F]{3,8})", page) or [None, "#4f46e5"])[1]
    subs = [_plain(x) for x in re.findall(r"<h3[^>]*>(.*?)</h3>", page, re.S)][:3]
    prices = [x for x in (_plain(v) for v in re.findall(r'font-size:22px[^>]*>(.*?)</p>', page, re.S))
              if x and len(x) <= 24][:3]
    subs = subs[:3]
    try:
        from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return ""
    font_path = ""
    for cand in (os.environ.get("ZK_FONT") or "",
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "NotoNaskhArabic.ttf"),
                 "/tmp/NotoNaskhArabic.ttf", "/app/NotoNaskhArabic.ttf"):
        if cand and os.path.exists(cand):
            font_path = cand
            break
    if not font_path:
        try:
            import urllib.request  # noqa: PLC0415
            font_path = "/tmp/NotoNaskhArabic.ttf"
            urllib.request.urlretrieve(
                "https://github.com/google/fonts/raw/main/ofl/notonaskharabic/"
                "NotoNaskhArabic%5Bwght%5D.ttf", font_path)
        except Exception:  # noqa: BLE001
            font_path = ""
    def shape(t: str) -> str:
        # PIL + خط Noto بيرسم العربي صح من غير reshape/bidi (اتأكدت بصورة تجربة:
        # reshape+get_display بيقلب الحروف).
        return t
    def col(hexv: str):
        h = hexv.lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        try:
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
        except Exception:  # noqa: BLE001
            return (79, 70, 229)
    W = 900
    H = 300 + 56 * len(subs) + 62 * len(prices) + 170
    img = Image.new("RGB", (W, H), (12, 15, 30))
    accent = col(acc)
    hero_path = site_image(slug, "hero")  # صورة حقيقية للموقع لو موجودة
    _note("preview hero for %s: %s" % (slug, "yes" if hero_path else "none"))
    if hero_path:
        try:
            from PIL import Image as _Img  # noqa: PLC0415
            ph = _Img.open(hero_path).convert("RGB")
            ph = ph.resize((W, int(W * ph.height / max(1, ph.width))))
            crop_h = min(420, ph.height)
            ph = ph.crop((0, 0, W, crop_h))
            H = crop_h + 300 + 56 * len(subs) + 62 * len(prices) + 150
            img = Image.new("RGB", (W, H), (12, 15, 30))
            img.paste(ph, (0, 0))
        except Exception:  # noqa: BLE001
            pass
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 10], fill=accent)
    top = (H - (300 + 56 * len(subs) + 62 * len(prices) + 150)) + 40
    def font(sz):
        if font_path:
            try:
                return ImageFont.truetype(font_path, sz)
            except Exception:  # noqa: BLE001
                pass
        return ImageFont.load_default()
    y = top
    d.text((W - 50, y), shape(title)[:60], font=font(46), fill=(255, 255, 255), anchor="ra")
    y += 90
    for i in range(0, len(hero), 42):
        d.text((W - 50, y), shape(hero[i:i + 42]), font=font(34), fill=(210, 214, 235), anchor="ra")
        y += 50
    y += 30
    d.rectangle([60, y, W - 60, y + 3], fill=accent)
    y += 40
    for s in subs:
        d.ellipse([W - 62, y + 12, W - 46, y + 28], fill=accent)
        d.text((W - 80, y), shape(s)[:56], font=font(28), fill=(235, 237, 245), anchor="ra")
        y += 56
    if prices:
        y += 18
        for pr in prices:
            d.text((W - 80, y), shape(pr)[:56], font=font(26), fill=accent, anchor="ra")
            y += 46
    y += 16
    d.text((W - 50, H - 56), shape("معاينة — " + str(slug)), font=font(22),
           fill=(120, 126, 150), anchor="ra")
    out = os.path.join("/tmp", "preview_%s.png" % re.sub(r"[^a-z0-9]", "", slug.lower())[:24])
    img.save(out, "PNG")
    return out


def build_doc(spec: dict) -> str:
    lang = "en" if spec.get("base") == "en" else "ar"
    direction = "ltr" if lang == "en" else "rtl"
    title = spec["title"]
    sub = spec["sub"]
    body = spec.get("doc_body") or []
    parts = []
    for head, text in body:
        parts.append("<h2>%s</h2>" % _html.escape(head))
        for para in (text if isinstance(text, list) else [text]):
            parts.append("<p>%s</p>" % _html.escape(str(para)))
    return ("<!doctype html><html lang=\"%s\" dir=\"%s\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>%s</title><style>%s</style></head><body><div class=\"sheet\">"
            "<h1>%s</h1><p class=\"sub\">%s</p>%s"
            "<div class=\"meta\">%s</div></div></body></html>"
            % (lang, direction, _html.escape(title), DOC_CSS, _html.escape(title),
               _html.escape(sub), "".join(parts),
               _html.escape("ZakAI · " + time.strftime("%Y-%m-%d"))))


def build(spec: dict) -> tuple[str, dict]:
    """يرجّع (html, meta)."""
    if spec["intent"] == "doc":
        html_text = build_doc(spec)
        return html_text, {"slug": spec["slug"], "title": spec["title"], "intent": "doc",
                           "file_name": spec["file_name"], "at": int(time.time()),
                           "size": len(html_text)}
    if spec["intent"] == "website":
        html_text = build_site(spec)
    else:
        html_text = build_app(spec)
    meta = {"slug": spec["slug"], "title": spec["title"], "intent": spec["intent"],
            "archetype": spec["archetype"], "file_name": spec["file_name"],
            "img_prompt": str((spec.get("content") or {}).get("img") or ""),
            "at": int(time.time()), "size": len(html_text)}
    return html_text, meta


# ------------------------------------------------------------------ delivery
START_AR = "تمام — ببني «%s» دلوقتي. دقيقة واحدة وابعتهولك."
START_EN = "On it — building “%s” now. Give me a minute and I'll send it."
DONE_AR = ("✅ *%s* جاهز وشغّال.\n\nافتحه من هنا:\n%s\n\n"
           "البيانات بتتحفظ على السيرفر — تفتحه من أي جهاز وتلاقي نفس الحاجات.")
DONE_EN = ("✅ *%s* is ready and working.\n\nOpen it here:\n%s\n\n"
           "Data is saved on the server — open it from any device and it's all there.")
EDIT_AR = "لو عايز تعدّل حاجة — الشكل أو الشاشات أو المحتوى — قوللي وأنا أعدّله على طول."
EDIT_EN = "Want anything changed — look, screens or content? Say the word and I'll update it."


async def _ui_lang(uid: int) -> str:
    try:
        import ai_bot  # noqa: PLC0415
        value = await ai_bot.ChatSetting.fetch(uid, "ui:lang")
        return "en" if value == "en" else "ar"
    except Exception:  # noqa: BLE001
        return "ar"



async def _send_preview(bot, chat_id: int, slug: str, lang: str) -> None:
    """صورة المعاينة بعد التسليم — في الخلفية عشان اللينك ما يستناهاش."""
    try:
        await bot.send_chat_action(chat_id=chat_id, action="upload_photo")
        _prev = await asyncio.to_thread(preview_png, slug)
        if not _prev:
            return
        from telebot.types import InputFile as _IF  # noqa: PLC0415
        await bot.send_photo(chat_id, _IF(_prev),
                             caption=("ده شكله دلوقتي — قوللي تعدّل إيه وأنا أعدّله على نفس اللينك."
                                      if lang != "en" else
                                      "Here's how it looks — tell me what to change."))
    except Exception as exc:  # noqa: BLE001
        _note("preview photo failed: %s: %s" % (type(exc).__name__, str(exc)[:120]))


async def _send_apk(bot, chat_id: int, spec: dict, html_text: str, lang: str) -> None:
    """بيبني APK من نفس كود التطبيق ويبعته — من غير أي خطوة على المستخدم."""
    title = spec.get("title") or spec.get("slug") or "app"
    slug = spec.get("slug") or "app"
    base = (title or slug).replace("/", "-").replace(" ", "-")[:40]
    path = ""
    try:
        import apk_build  # noqa: PLC0415
        path = await asyncio.to_thread(apk_build.build_apk, slug, html_text, title)
    except Exception as exc:  # noqa: BLE001
        logger.warning("apk build failed: %s", type(exc).__name__)
        return
    try:
        from telebot.types import InputFile  # noqa: PLC0415
        with open(path, "rb") as fh:
            await bot.send_document(chat_id, InputFile(fh, "%s.apk" % base),
                                    visible_file_name="%s.apk" % base,
                                    caption=("نسخة أندرويد — ثبّتها من «مصادر غير معروفة»"
                                             if lang != "en" else "Android build (APK)"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("apk send failed: %s", type(exc).__name__)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def flow_go(bot, chat_id: int, uid: int, intent: str, values: dict,
                  gate=None) -> bool:
    """المسار الكامل: خصم → توليد → نشر → تسليم رابط. مفيش رسالة خطأ للمستخدم."""
    values = dict(values or {})
    lang = await _ui_lang(uid)
    topic = (values.get("topic") or "").strip()
    if intent in ("app", "website"):
        _g = guess_intent(topic)
        if _g and _g != intent:
            _note("flow intent corrected: %s -> %s (%r)" % (intent, _g, topic[:60]))
            intent = _g
    title_hint = topic[:50] or ("تطبيق" if intent == "app" else "موقع")
    if gate is not None:
        try:
            if not await gate(bot, chat_id, uid, "app", lang):
                return True
        except Exception:  # noqa: BLE001
            pass
    try:
        await bot.send_message(chat_id, (START_EN if lang == "en" else START_AR) % title_hint)
    except Exception:  # noqa: BLE001
        pass

    spec = make_spec(intent, values, topic, lang)
    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing")
    except Exception:  # noqa: BLE001
        pass
    _t_enrich = time.time()
    try:
        spec = await enrich(spec)
    except Exception:  # noqa: BLE001
        pass
    _enrich_ms = int((time.time() - _t_enrich) * 1000)
    spec = fix_title(spec)
    _note("flow timing: enrich=%dms" % _enrich_ms)
    _t_build = time.time()
    html_text, meta = build(spec)
    _build_ms = int((time.time() - _t_build) * 1000)
    _note("flow timing: build=%dms" % _build_ms)
    # بوابة جودة في مسار البوت كمان: محاولة تانية لو المخرج ضعيف
    _issues = quality_issues(spec, html_text)
    if _issues:
        _note("flow quality attempt1: %s" % ",".join(_issues))
        try:
            _hint = "عناصر items بأسعار حقيقية، عنوان why يخص النشاط، وimg إنجليزي قصير"
            _spec2 = dict(spec)
            _spec2.pop("content", None)
            _spec2 = await enrich(_spec2, hint=_hint)
            _html2, _meta2 = build(_spec2)
            if len(quality_issues(_spec2, _html2)) < len(_issues):
                spec, html_text, meta = _spec2, _html2, _meta2
                _issues = quality_issues(spec, html_text)
                _note("flow quality attempt2: %s" % (",".join(_issues) or "ok"))
        except Exception as _exc:  # noqa: BLE001
            _note("flow retry failed: %s" % type(_exc).__name__)
    stored = False
    _t_store = time.time()
    try:
        stored = await publish(spec["slug"], html_text, meta)
    except Exception:  # noqa: BLE001
        stored = False
    _note("flow timing: store=%dms total=%dms" % (int((time.time() - _t_store) * 1000),
                                                  int((time.time() - _t_enrich) * 1000)))
    url = "%s/a/%s" % (base_url(), spec["slug"])
    label = ("افتح الموقع" if intent == "website" else "افتح التطبيق") if lang != "en" else (
        "Open the site" if intent == "website" else "Open the app")
    if stored:
        try:
            from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup  # noqa: PLC0415
            kb = InlineKeyboardMarkup()
            kb.add(InlineKeyboardButton(label, url=url))
            await bot.send_message(chat_id, (DONE_EN if lang == "en" else DONE_AR)
                                   % (spec["title"], url), reply_markup=kb,
                                   disable_web_page_preview=False)
            await bot.send_message(chat_id, EDIT_EN if lang == "en" else EDIT_AR)
            # المعاينة في الخلفية: اللينك يوصل فورًا والصورة بعده — مش بتأخّر التسليم
            try:
                asyncio.create_task(_send_preview(bot, chat_id, spec["slug"], lang))
            except Exception as exc:  # noqa: BLE001
                _note("preview task failed: %s: %s" % (type(exc).__name__, str(exc)[:120]))
            try:  # آخر حاجة اتبنت للمستخدم — عشان «ورّيني شكله» بعدين
                import ai_bot as _ai  # noqa: PLC0415
                await _ai.ChatSetting.put(uid, "build:last_slug", spec["slug"])
            except Exception:  # noqa: BLE001
                pass
            if intent != "website":
                try:
                    asyncio.create_task(_send_apk(bot, chat_id, spec, html_text, lang))
                except Exception:  # noqa: BLE001
                    pass
            return True
        except Exception:  # noqa: BLE001
            pass
    # مسار الاحتياط: الملف نفسه — بيفتح في أي متصفح ويشتغل بنفس الكود
    try:
        import io  # noqa: PLC0415
        from telebot.types import InputFile  # noqa: PLC0415
        await bot.send_message(chat_id, (START_EN if lang == "en" else START_AR) % spec["title"])
        await bot.send_document(chat_id,
                                InputFile(io.BytesIO(html_text.encode("utf-8")), spec["file_name"]),
                                visible_file_name=spec["file_name"],
                                caption=(DONE_EN if lang == "en" else DONE_AR) % (spec["title"], url))
        return True
    except Exception:  # noqa: BLE001
        try:
            await bot.send_message(chat_id, DONE_EN % (spec["title"], url) if lang == "en"
                                   else DONE_AR % (spec["title"], url))
        except Exception:  # noqa: BLE001
            pass
    return True
