"""ذكاء اصطناعي بيعدّل البوت من كلام عبدو — اقتراح أولًا، وفرق واضح، ومفيش تطبيق غير بموافقته.

القواعد:
  * المدخل: الأدمن بس (اللوحة أو تليجرام) — مفيش وصول لأي مستخدم تاني.
  * كل طلب بيتحوّل لخطة (JSON) بتعرض «قبل/بعد» وأثرها، ومفيش كتابة قبل «طبّق».
  * بعد التطبيق: فحص تلقائي؛ لو فشل بيرجع القيمة القديمة ويقول إنه رجع.
  * ممنوع يلمس التوكنات أو مفاتيح الدفع أو كلمات السر.
  * تغيير أسعار النقاط محتاج تأكيد صريح منفصل.
  * أي تعديل بيتسجل: التاريخ، نص الطلب، الخطة، الفرق، النتيجة.
"""
from __future__ import annotations

import json
import time

import accounts

TABLE = (
    "CREATE TABLE IF NOT EXISTS botedit_log ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, request TEXT, kind TEXT,"
    " target TEXT, before_value TEXT, after_value TEXT, summary TEXT, impact TEXT,"
    " status TEXT, note TEXT)"
)

FORBIDDEN = ("token", "secret", "password", "passwd", "api_key", "apikey", "private_key",
             "admin_panel_password", "bot_token", "github_token", "webhook_secret",
             "cookies", "session_key", "كلمة السر", "التوكن", "المفتاح السري")

POINTS_KEYS = ("cost_image", "cost_video", "cost_file", "cost_app", "cost_channel_month",
               "cost_channel_daily_bonus", "daily", "welcome", "daily_cap", "referral_points",
               "free_video_day", "trial_hours", "low_at", "cap_video_day", "cap_app_day")

SYSTEM_PROMPT = """أنت مساعد بيعدّل بوت تليجرام اسمه «ذكية». بتفهم طلب المدير بالعربي وترجّع ٥ سطور بس، كل سطر "اسم: قيمة".

المسموح بس:
- text: تغيير نص بيظهر للمستخدم. key = مفتاح النص (زي start.welcome)، value = النص الجديد كامل.
- points: تغيير رقم من أرقام النقاط/التكلفة. key = واحد من: %s. value = رقم صحيح.
- code: لو التغيير محتاج تعديل كود. summary = إيه اللي هيتغير، impact = أثره على المستخدم.
- answer: لو الطلب مش واضح. question = سؤال واحد قصير.

الشكل بالظبط (٥ سطور، مفيش أي كلام تاني):
kind: text
key: start.welcome
value: أهلا بيك في ذكية
summary: تغيير رسالة الترحيب
impact: كل مستخدم جديد هيشوف النص الجديد

الأرقام إنجليزي (1,2,3). لو مش متأكد استخدم kind: answer واسأل سؤال واحد.
""" % ", ".join(POINTS_KEYS)


def _db():
    conn = accounts._db()
    if conn is None:
        return None
    accounts._exec(conn, TABLE)
    return conn


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _blocked(text: str) -> bool:
    low = (text or "").lower()
    return any(word in low for word in FORBIDDEN)


_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _norm(value):
    if isinstance(value, str):
        return value.translate(_AR_DIGITS).strip()
    return value


def _parse_lines(raw: str) -> dict:
    """بيقرا صيغة السطور "اسم: قيمة" اللي بنطلبها من الموديل."""
    out = {}
    for line in (raw or "").splitlines():
        line = line.strip().lstrip("-*• ").strip()
        if not line or ":" not in line:
            continue
        name, _, value = line.partition(":")
        name = name.strip().lower()
        if name in ("kind", "key", "value", "summary", "impact", "question"):
            out[name] = value.strip()
    if not out.get("kind"):
        return {}
    kind = str(out.get("kind") or "").strip().lower()
    if kind not in ("text", "points", "code", "answer"):
        return {}
    return {"kind": kind, "key": str(out.get("key") or "").strip()[:120],
            "value": _norm(out.get("value")), "summary": str(out.get("summary") or "")[:600],
            "impact": str(out.get("impact") or "")[:600],
            "question": str(out.get("question") or "")[:400]}


def _parse(raw: str) -> dict:
    """بيقرا رد الموديل: سطور أولًا، وبعدها JSON لو الشكل مختلف."""
    lined = _parse_lines(raw)
    if lined:
        return lined
    text = (raw or "").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return {"kind": "answer", "question": "مش فاهم الطلب كفاية — اكتبه بصيغة أوضح؟"}
    try:
        data = json.loads(text[start:end + 1])
    except Exception:  # noqa: BLE001
        return {"kind": "answer", "question": "مش فاهم الطلب كفاية — اكتبه بصيغة أوضح؟"}
    kind = str(data.get("kind") or "answer").strip().lower()
    plan = {"kind": kind,
            "key": str(data.get("key") or "").strip()[:120],
            "value": _norm(data.get("value")),
            "summary": str(data.get("summary") or "").strip()[:600],
            "impact": str(data.get("impact") or "").strip()[:600],
            "question": str(data.get("question") or "").strip()[:400]}
    if kind not in ("text", "points", "code", "answer"):
        plan["kind"] = "answer"
        plan["question"] = plan["question"] or "مش فاهم الطلب — توضّح أكتر؟"
    return plan


def _current_value(kind: str, key: str):
    conn = _db()
    if conn is None:
        return None
    if kind == "text":
        storage = key if key.startswith("i18n:") else "i18n:ar:" + key
        rows = accounts._rows(conn, "SELECT value FROM admin_texts WHERE key = ?", (storage,))
        return rows[0]["value"] if rows else None
    if kind == "points":
        import points_core as pts  # noqa: PLC0415
        return (pts.config() or {}).get(key)
    return None


def plan(request: str, ask) -> dict:
    """بيجهّز خطة تغيير ويعرضها قبل/بعد. مفيش أي كتابة هنا."""
    request = (request or "").strip()[:800]
    if not request:
        return {"ok": False, "error": "اكتب طلبك الأول"}
    if _blocked(request):
        return {"ok": False, "error": "الطلب ده بيلمس توكنات/مفاتيح دفع/كلمات سر — ممنوع من الأساس"}
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": request}]
    raw = ""
    try:
        raw = ask(messages) or ""
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "الموديل مش راد دلوقتي: %s" % type(exc).__name__}
    data = _parse(raw)
    if data["kind"] == "answer" and not data.get("question"):
        data = _parse(raw)
    if data["kind"] == "answer" and raw.strip() and "{" not in raw:
        # الموديل رد بكلام عادي: بنعيد عليه مرة واحدة بصيغة صارمة
        try:
            retry = ask(messages + [{"role": "assistant", "content": raw[:400]},
                                    {"role": "user",
                                     "content": "رجّع JSON بس بالشكل المطلوب، من غير أي كلام."}])
            again = _parse(retry or "")
            if again["kind"] != "answer" or again.get("question"):
                data = again
        except Exception:  # noqa: BLE001
            pass
    kind = data["kind"]
    if kind == "points":
        try:
            data["value"] = int(float(str(_norm(data.get("value"))).replace(",", ".")))
        except (TypeError, ValueError):
            data = {"kind": "answer", "question": "الرقم الجديد كام بالظبط؟",
                    "summary": "", "impact": ""}
    if kind in ("text", "points") and not data.get("key"):
        data = {"kind": "answer", "question": "أي نص/رقم بالظبط تحب أغيّره؟",
                "summary": "", "impact": ""}
    if kind == "text" and _blocked(str(data.get("key")) + " " + str(data.get("value"))):
        return {"ok": False, "error": "التغيير ده بيلمس بيانات حساسة — ممنوع"}
    before = _current_value(kind, data.get("key") or "") if kind in ("text", "points") else None
    conn = _db()
    plan_id = 0
    if conn is not None:
        accounts._exec(conn,
                       "INSERT INTO botedit_log (at, request, kind, target, before_value,"
                       " after_value, summary, impact, status, note)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (_now(), request, kind, data.get("key") or "",
                        "" if before is None else str(before),
                        "" if data.get("value") is None else str(data.get("value")),
                        data.get("summary") or "", data.get("impact") or "",
                        "مقترح", data.get("question") or ""))
        rows = accounts._rows(conn, "SELECT id FROM botedit_log ORDER BY id DESC LIMIT 1")
        plan_id = int(rows[0]["id"]) if rows else 0
    return {"ok": True, "raw": (raw or "")[:400], "id": plan_id, "kind": kind,
            "key": data.get("key") or "",
            "before": before, "after": data.get("value"),
            "summary": data.get("summary") or "", "impact": data.get("impact") or "",
            "question": data.get("question") or "",
            "needs_confirm": kind == "points",
            "needs_deploy": kind == "code",
            "can_apply": kind in ("text", "points")}


def apply(plan_id: int, confirm_points: bool = False) -> dict:
    """بيطبّق خطة محفوظة، ويفحص بعدها، ويرجع القيمة القديمة لو الفحص فشل."""
    conn = _db()
    if conn is None:
        return {"ok": False, "error": "الداتابيز مش متاحة"}
    rows = accounts._rows(conn, "SELECT * FROM botedit_log WHERE id = ?", (int(plan_id),))
    if not rows:
        return {"ok": False, "error": "الخطة مش موجودة"}
    row = rows[0]
    kind = row.get("kind") or ""
    key = row.get("target") or ""
    before = row.get("before_value")
    after = row.get("after_value")
    if kind not in ("text", "points"):
        return {"ok": False, "error": "النوع ده مش بيتطبق من هنا (محتاج كود/ديبلوي)"}
    if kind == "points" and not confirm_points:
        return {"ok": False, "error": "تغيير أسعار النقاط محتاج تأكيد منفصل (confirm_points=true)"}
    if _blocked(str(key) + " " + str(after)):
        return {"ok": False, "error": "التغيير ده بيلمس بيانات حساسة — ممنوع"}
    try:
        if kind == "text":
            storage = key if key.startswith("i18n:") else "i18n:ar:" + key
            if accounts._rows(conn, "SELECT 1 FROM admin_texts WHERE key = ?", (storage,)):
                accounts._exec(conn, "UPDATE admin_texts SET value = ?, updated_at = ?"
                                     " WHERE key = ?", (str(after), _now(), storage))
            else:
                accounts._exec(conn, "INSERT INTO admin_texts (key, value, updated_at)"
                                     " VALUES (?,?,?)", (storage, str(after), _now()))
        else:
            import points_core as pts  # noqa: PLC0415
            pts.save_config({key: after})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "التطبيق فشل: %s" % type(exc).__name__}

    # فحص بعد التطبيق: القيمة اتكتبت فعلًا؟ والنصوص اتحمّلت في البوت؟
    ok, note = True, ""
    try:
        now_value = _current_value(kind, key)
        if str(now_value) != str(after):
            ok, note = False, "القيمة ماتكتبتش زي ما هي"
    except Exception as exc:  # noqa: BLE001
        ok, note = False, "الفحص فشل: %s" % type(exc).__name__
    if ok and kind == "text":
        try:
            import ai_bot  # noqa: PLC0415
            ai_bot.load_text_overrides()
        except Exception as exc:  # noqa: BLE001
            ok, note = False, "البوت ماقدرش يحمّل النصوص: %s" % type(exc).__name__

    status = "اتطبق" if ok else "رجع"
    if not ok:
        try:
            if kind == "text":
                storage = key if key.startswith("i18n:") else "i18n:ar:" + key
                if before is None:
                    accounts._exec(conn, "DELETE FROM admin_texts WHERE key = ?", (storage,))
                else:
                    accounts._exec(conn, "UPDATE admin_texts SET value = ?, updated_at = ?"
                                         " WHERE key = ?", (str(before), _now(), storage))
            else:
                import points_core as pts  # noqa: PLC0415
                pts.save_config({key: before})
            note = (note + " — رجعت القيمة القديمة").strip()
        except Exception as exc:  # noqa: BLE001
            note = (note + " — والرجوع فشل كمان: %s" % type(exc).__name__).strip()
    accounts._exec(conn, "UPDATE botedit_log SET status = ?, note = ? WHERE id = ?",
                   (status, note, int(plan_id)))
    return {"ok": ok, "status": status, "note": note, "key": key,
            "before": before, "after": after if ok else before}


def history(limit: int = 30) -> list[dict]:
    conn = _db()
    if conn is None:
        return []
    rows = accounts._rows(conn, "SELECT * FROM botedit_log ORDER BY id DESC LIMIT ?",
                          (int(limit),))
    return rows or []


def undo(plan_id: int) -> dict:
    """بيرجّع القيمة اللي كانت قبل تعديل قديم."""
    conn = _db()
    if conn is None:
        return {"ok": False, "error": "الداتابيز مش متاحة"}
    rows = accounts._rows(conn, "SELECT * FROM botedit_log WHERE id = ?", (int(plan_id),))
    if not rows:
        return {"ok": False, "error": "التعديل مش موجود"}
    row = rows[0]
    kind, key, before = row.get("kind") or "", row.get("target") or "", row.get("before_value")
    try:
        if kind == "text":
            storage = key if key.startswith("i18n:") else "i18n:ar:" + key
            if before is None:
                accounts._exec(conn, "DELETE FROM admin_texts WHERE key = ?", (storage,))
            else:
                accounts._exec(conn, "UPDATE admin_texts SET value = ?, updated_at = ?"
                                     " WHERE key = ?", (str(before), _now(), storage))
            import ai_bot  # noqa: PLC0415
            ai_bot.load_text_overrides()
        elif kind == "points":
            import points_core as pts  # noqa: PLC0415
            pts.save_config({key: before})
        else:
            return {"ok": False, "error": "النوع ده مش بيتلغي من هنا"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "الإلغاء فشل: %s" % type(exc).__name__}
    accounts._exec(conn, "UPDATE botedit_log SET status = 'اتلغى', note = ? WHERE id = ?",
                   ("رجعت القيمة القديمة", int(plan_id)))
    return {"ok": True, "key": key, "restored": before}


def manual_plan(kind: str, key: str, value) -> dict:
    """خطة يدوية من نماذج جاهزة في اللوحة — من غير أي موديل، فمضمونة."""
    kind = str(kind or "").strip()
    key = str(key or "").strip()[:120]
    if kind not in ("text", "points"):
        return {"ok": False, "error": "النوع لازم text أو points"}
    if not key:
        return {"ok": False, "error": "المفتاح ناقص"}
    if _blocked(key + " " + str(value)):
        return {"ok": False, "error": "التغيير ده بيلمس بيانات حساسة — ممنوع"}
    if kind == "points":
        if key not in POINTS_KEYS:
            return {"ok": False, "error": "المفتاح مش من أرقام النقاط: " + key}
        try:
            value = int(float(_norm(str(value)).replace(",", ".")))
        except (TypeError, ValueError):
            return {"ok": False, "error": "القيمة لازم رقم صحيح"}
    before = _current_value(kind, key)
    conn = _db()
    plan_id = 0
    if conn is not None:
        accounts._exec(conn,
                       "INSERT INTO botedit_log (at, request, kind, target, before_value,"
                       " after_value, summary, impact, status, note)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (_now(), "نموذج جاهز: %s = %s" % (key, value), kind, key,
                        "" if before is None else str(before), str(value),
                        "تعديل يدوي من اللوحة", "", "مقترح", ""))
        rows = accounts._rows(conn, "SELECT id FROM botedit_log ORDER BY id DESC LIMIT 1")
        plan_id = int(rows[0]["id"]) if rows else 0
    return {"ok": True, "id": plan_id, "kind": kind, "key": key,
            "before": before, "after": value, "can_apply": True,
            "needs_confirm": kind == "points", "needs_deploy": False,
            "summary": "تعديل يدوي", "impact": "", "question": ""}


def points_keys() -> list:
    return list(POINTS_KEYS)
