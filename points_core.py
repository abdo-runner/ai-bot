"""نقاط ذكية — الرصيد والحد اليومي على المخرجات التقيلة بس.

قواعد ثابتة:
  * الكلام العادي (نص وصوت) مجاني ومفتوح: مفيش نقاط ومفيش حد يومي.
  * النقاط على المخرجات بس: صورة، فيديو، ملف/تطبيق كامل.
  * الحد اليومي شامل كل الخدمات مع بعض، مش لكل خدمة لوحدها.
  * مفيش أي كلام عن فلوس أو إحالة قبل ما الرصيد يخلص.
  * كل الأرقام في مكان واحد: config:points في key_values، وبتتعدل من لوحة الأدمن.
  * مفيش تفعيل تلقائي للشحن: التأكيد ضغطة أدمن بس (نفس تنظيم الدفع اليدوي).
"""
from __future__ import annotations

import json
import time

import accounts

DEFAULT_POINTS = {
    # الرصيد
    "welcome": 20,            # أول ما يسجّل
    "daily": 10,              # كل يوم ينزل له
    "trial_hours": 24,        # أول ٢٤ ساعة مجاني بالكامل: صفر نقاط وصفر حد
    # تكلفة المخرجات
    "cost_image": 1,
    "cost_video": 3,
    "cost_file": 5,
    "cost_app": 20,
    "cost_channel_month": 100,
    "cost_channel_daily_bonus": 40,
    # الحد اليومي على المخرجات (شامل كل الخدمات مع بعض، من غير فتح القنوات)
    "daily_cap": 120,
    # سقوف عددية لكل نوع في اليوم (حماية حقيقية للسيرفر)
    "cap_channel_day": 1,
    "cap_app_day": 3,
    "cap_video_day": 20,
    # فيديو واحد مجاني كل يوم؛ الزيادة بنقاط
    "free_video_day": 1,
    "cap_channel_daily_day": 1,
    # التحذير إن الرصيد قرّب يخلص (من غير أي كلام فلوس)
    "low_at": 5,
    # الإحالة: المُحيل بس، والمُحال ماياخدش حاجة
    "referral_points": 25,
    # القنوات
    "channel_extra_refs": 10,
    "channel_extra_points": 300,
    "channel_daily_refs": 5,
    "channel_daily_points": 100,
    # الشحن — السوق مصري بس دلوقتي، والعملة جزء من الإعداد
    # الباقات: كل باقة اسمها ونقاطها وسعرها بالدولار — مفيش سعر للنقطة في الكود
    "packages_v": 2,
    "topups": [
        {"name": "١٠٠ نقطة", "points": 100, "price_usd": 60.0},
        {"name": "٥٠ نقطة", "points": 50, "price_usd": 30.0},
        {"name": "١٠ نقاط", "points": 10, "price_usd": 3.0},
    ],
}

KV_KEY = "config:points"
_TABLES = {"ok": False}

KIND_COST = {"image": "cost_image", "video": "cost_video", "file": "cost_file",
             "app": "cost_app", "channel": "cost_channel_month",
             "channel_daily": "cost_channel_daily_bonus"}
KIND_LABEL = {"image": "صورة", "video": "فيديو", "file": "ملف", "app": "تطبيق",
              "channel": "قناة شهر", "channel_daily": "زيادة حد القناة"}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _day() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _db():
    conn = accounts._db()
    if conn is None:
        return None
    if not _TABLES["ok"]:
        for sql in (
            "CREATE TABLE IF NOT EXISTS point_wallets (tg_id TEXT PRIMARY KEY,"
            " balance INTEGER DEFAULT 0, updated TEXT, created TEXT)",
            "CREATE TABLE IF NOT EXISTS point_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " tg_id TEXT, delta INTEGER, reason TEXT, ref TEXT, created TEXT)",
            "CREATE TABLE IF NOT EXISTS point_daily (tg_id TEXT, day TEXT,"
            " spent INTEGER DEFAULT 0, PRIMARY KEY (tg_id, day))",
            "CREATE TABLE IF NOT EXISTS point_kind_daily (tg_id TEXT, day TEXT, kind TEXT,"
            " n INTEGER DEFAULT 0, PRIMARY KEY (tg_id, day, kind))",
            "CREATE TABLE IF NOT EXISTS point_flags (tg_id TEXT PRIMARY KEY,"
            " low_day TEXT, empty_day TEXT, daily_day TEXT)",
            "CREATE TABLE IF NOT EXISTS point_channels (tg_id TEXT, slot INTEGER,"
            " unlocked_at TEXT, PRIMARY KEY (tg_id, slot))",
            "CREATE INDEX IF NOT EXISTS idx_point_ledger_tg ON point_ledger (tg_id)",
        ):
            accounts._exec(conn, sql)
        cols = {row.get("name") for row in accounts._rows(conn, "PRAGMA table_info(point_wallets)")}
        if "created" not in cols:
            accounts._exec(conn, "ALTER TABLE point_wallets ADD COLUMN created TEXT")
        _TABLES["ok"] = True
    return conn


# ------------------------------------------------------------------- config
def config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_POINTS))
    conn = _db()
    if conn is not None:
        rows = accounts._rows(conn, "SELECT value FROM key_values WHERE key = ?", (KV_KEY,))
        if rows:
            try:
                saved = json.loads(rows[0]["value"])
            except Exception:  # noqa: BLE001
                saved = None
            if isinstance(saved, dict):
                for key in DEFAULT_POINTS:
                    if key in saved and key != "topups":
                        try:
                            cfg[key] = int(saved[key])
                        except (TypeError, ValueError):
                            pass
                tops = saved.get("topups")
                # ترحيل مرة واحدة: أي باقات محفوظة قبل نسخة الباقات بالدولار بتتبدّل بالافتراضية
                if int(saved.get("packages_v") or 0) < 2:
                    cfg["topups"] = json.loads(json.dumps(DEFAULT_POINTS["topups"]))
                    accounts._exec(conn, "INSERT INTO key_values (key, value) VALUES (?,?)"
                                         " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                   (KV_KEY, json.dumps(cfg, ensure_ascii=False)))
                elif isinstance(tops, list) and tops:
                    clean = []
                    for item in tops:
                        try:
                            clean.append({"name": str(item.get("name") or ("%d نقطة" % int(item["points"]))),
                                          "points": int(item["points"]),
                                          "price_usd": float(item.get("price_usd") or 0)})
                        except (KeyError, TypeError, ValueError):
                            continue
                    if clean and all(item.get("price_usd") for item in clean):
                        cfg["topups"] = clean
    return cfg


def save_config(data: dict) -> dict:
    """بيحفظ الأرقام اللي جت بس، والباقي بيفضل زي ما هو."""
    cfg = config()
    for key in DEFAULT_POINTS:
        if key in data and key != "topups":
            try:
                cfg[key] = max(0, int(data[key]))
            except (TypeError, ValueError):
                pass
    tops = data.get("topups")
    if isinstance(tops, list) and tops:
        clean = []
        for item in tops:
            try:
                points = int(item["points"])
                price = float(item.get("price_usd")
                              if item.get("price_usd") is not None
                              else item.get("price") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            if points <= 0 or price <= 0:
                continue
            clean.append({"name": str(item.get("name") or ("%d نقطة" % points)),
                          "points": points, "price_usd": price})
        if clean:
            cfg["topups"] = clean
    conn = _db()
    if conn is not None:
        accounts._exec(conn, "INSERT INTO key_values (key, value) VALUES (?,?)"
                             " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                       (KV_KEY, json.dumps(cfg, ensure_ascii=False)))
    return cfg


def seed_once() -> bool:
    """بيكتب الأرقام الافتراضية مرة واحدة بس لو مفيش إعداد محفوظ — بعد كده اللوحة هي المصدر."""
    conn = _db()
    if conn is None:
        return False
    rows = accounts._rows(conn, "SELECT value FROM key_values WHERE key = ?", (KV_KEY,))
    if rows:
        return False
    save_config(DEFAULT_POINTS)
    return True


# ------------------------------------------------------------------ balance
def balance(tg_id: int | str) -> int:
    conn = _db()
    if conn is None:
        return 0
    rows = accounts._rows(conn, "SELECT balance FROM point_wallets WHERE tg_id = ?",
                          (str(tg_id),))
    return int(rows[0]["balance"]) if rows else 0


def _set_balance(conn, tg_id: str, value: int) -> None:
    accounts._exec(conn, "INSERT INTO point_wallets (tg_id, balance, updated) VALUES (?,?,?)"
                         " ON CONFLICT(tg_id) DO UPDATE SET balance = excluded.balance,"
                         " updated = excluded.updated",
                   (tg_id, int(value), _now()))


def grant(tg_id: int | str, points: int, reason: str, ref: str = "") -> int:
    """بيزود رصيد وبيسجّل الحركة. بيرجع الرصيد الجديد."""
    conn = _db()
    if conn is None or not points:
        return 0
    tg = str(tg_id)
    new_balance = balance(tg) + int(points)
    _set_balance(conn, tg, new_balance)
    accounts._exec(conn, "INSERT INTO point_ledger (tg_id, delta, reason, ref, created)"
                         " VALUES (?,?,?,?,?)", (tg, int(points), reason, ref, _now()))
    return new_balance


def joined_at(tg_id: int | str) -> str:
    conn = _db()
    if conn is None:
        return ""
    rows = accounts._rows(conn, "SELECT created FROM point_wallets WHERE tg_id = ?",
                          (str(tg_id),))
    return (rows[0].get("created") or "") if rows else ""


def ensure(tg_id: int | str) -> int:
    """أول مرة: رصيد ترحيب مرة واحدة بس، وبنثبت وقت الانضمام للفترة المجانية."""
    conn = _db()
    if conn is None:
        return 0
    rows = accounts._rows(conn, "SELECT tg_id FROM point_wallets WHERE tg_id = ?",
                          (str(tg_id),))
    if rows:
        return balance(tg_id)
    cfg = config()
    new_balance = grant(tg_id, int(cfg["welcome"]), "welcome")
    accounts._exec(conn, "UPDATE point_wallets SET created = ? WHERE tg_id = ? AND"
                         " (created IS NULL OR created = '')", (_now(), str(tg_id)))
    return new_balance


def trial_hours_left(tg_id: int | str) -> float:
    """كام ساعة فاضلة في الفترة المجانية (٠ = خلصت)."""
    cfg = config()
    hours = float(cfg.get("trial_hours") or 0)
    if hours <= 0:
        return 0.0
    started = joined_at(tg_id)
    if not started:
        return 0.0
    try:
        began = time.mktime(time.strptime(started, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except ValueError:
        return 0.0
    left = (began + hours * 3600 - time.time()) / 3600
    return round(max(0.0, left), 1)


def in_trial(tg_id: int | str) -> bool:
    return trial_hours_left(tg_id) > 0


def daily_tick(tg_id: int | str) -> int:
    """بينزل الرصيد اليومي مرة واحدة في اليوم — بيتنادى مع أول كلام في اليوم."""
    conn = _db()
    if conn is None:
        return 0
    tg = str(tg_id)
    today = _day()
    rows = accounts._rows(conn, "SELECT daily_day FROM point_flags WHERE tg_id = ?", (tg,))
    if rows and (rows[0].get("daily_day") or "") == today:
        return 0
    cfg = config()
    if rows:
        accounts._exec(conn, "UPDATE point_flags SET daily_day = ? WHERE tg_id = ?", (today, tg))
    else:
        accounts._exec(conn, "INSERT INTO point_flags (tg_id, daily_day) VALUES (?,?)",
                       (tg, today))
    return grant(tg, int(cfg["daily"]), "daily", ref=today)


def kind_today(tg_id: int | str, kind: str) -> int:
    conn = _db()
    if conn is None:
        return 0
    rows = accounts._rows(conn, "SELECT n FROM point_kind_daily WHERE tg_id = ? AND day = ?"
                                " AND kind = ?", (str(tg_id), _day(), kind))
    return int(rows[0]["n"]) if rows else 0


def spent_today(tg_id: int | str) -> int:
    conn = _db()
    if conn is None:
        return 0
    rows = accounts._rows(conn, "SELECT spent FROM point_daily WHERE tg_id = ? AND day = ?",
                          (str(tg_id), _day()))
    return int(rows[0]["spent"]) if rows else 0


def state(tg_id: int | str) -> dict:
    cfg = config()
    bal = balance(tg_id)
    cap = int(cfg["daily_cap"])
    used = spent_today(tg_id)
    if bal <= 0:
        mode = "empty"
    elif bal <= int(cfg["low_at"]):
        mode = "low"
    else:
        mode = "ok"
    return {"balance": bal, "daily_cap": cap, "daily_used": used,
            "daily_left": max(0, cap - used), "mode": mode}


def can_spend(tg_id: int | str, kind: str) -> tuple[bool, dict]:
    """هل ينفع يستهلك من نوع معيّن؟ (kind: image/video/file)"""
    cfg = config()
    cost = int(cfg.get(KIND_COST.get(kind, ""), 0) or 0)
    st = state(tg_id)
    if in_trial(tg_id):
        return True, dict(st, cost=0, reason="trial", trial_left=trial_hours_left(tg_id))
    if cost <= 0:
        return True, dict(st, cost=0, reason="free")
    free_day = int(cfg.get("free_video_day", 0) or 0)
    if kind == "video" and free_day > 0 and kind_today(tg_id, kind) < free_day:
        return True, dict(st, cost=0, reason="free-day")
    if st["balance"] < cost:
        return False, dict(st, cost=cost, reason="balance")
    if kind in ("image", "video", "file", "app") and st["daily_left"] < cost:
        return False, dict(st, cost=cost, reason="daily")
    cap = int(cfg.get("cap_%s_day" % kind, 0) or 0)
    if cap > 0:
        used = kind_today(tg_id, kind)
        if used >= cap:
            return False, dict(st, cost=cost, reason="kind-cap", cap=cap, used=used)
    return True, dict(st, cost=cost, reason="ok")


def refund(tg_id: int | str, kind: str, ref: str = "") -> int:
    """بيرجّع تكلفة نوع معيّن لو التنفيذ فشل بعد الخصم. بيرجع اللي رجع فعلًا."""
    try:
        cost = int(config().get(KIND_COST.get(kind, ""), 0) or 0)
    except Exception:  # noqa: BLE001
        cost = 0
    if cost <= 0:
        return 0
    try:
        return int(grant(tg_id, cost, "refund:" + str(kind), ref=ref) and cost)
    except Exception:  # noqa: BLE001
        return 0


def spend(tg_id: int | str, kind: str, ref: str = "") -> tuple[bool, dict]:
    """بيخصم التكلفة لو ينفع، وبيسجّل الحركة. بيرجع (تم؟، الحالة)."""
    ok, info = can_spend(tg_id, kind)
    if not ok:
        return False, info
    cost = int(info["cost"])
    if cost <= 0 and info.get("reason") != "free-day":
        return True, info
    conn = _db()
    if conn is None:
        return (True, info) if cost <= 0 else (False, info)
    tg = str(tg_id)
    if cost > 0:
        _set_balance(conn, tg, balance(tg) - cost)
        accounts._exec(conn, "INSERT INTO point_ledger (tg_id, delta, reason, ref, created)"
                             " VALUES (?,?,?,?,?)", (tg, -cost, kind, ref, _now()))
    day = _day()
    rows = accounts._rows(conn, "SELECT spent FROM point_daily WHERE tg_id = ? AND day = ?",
                          (tg, day))
    if rows:
        accounts._exec(conn, "UPDATE point_daily SET spent = spent + ? WHERE tg_id = ? AND day = ?",
                       (cost, tg, day))
    else:
        accounts._exec(conn, "INSERT INTO point_daily (tg_id, day, spent) VALUES (?,?,?)",
                       (tg, day, cost))
    krows = accounts._rows(conn, "SELECT n FROM point_kind_daily WHERE tg_id = ? AND day = ?"
                                 " AND kind = ?", (tg, day, kind))
    if krows:
        accounts._exec(conn, "UPDATE point_kind_daily SET n = n + 1 WHERE tg_id = ? AND day = ?"
                             " AND kind = ?", (tg, day, kind))
    else:
        accounts._exec(conn, "INSERT INTO point_kind_daily (tg_id, day, kind, n) VALUES (?,?,?,1)",
                       (tg, day, kind))
    return True, state(tg)


# ------------------------------------------------------------------ referral
def referral_pair(tg_owner: int | str, tg_joined: int | str) -> dict:
    """الإحالة: المُحيل بس بياخد النقاط. المُحال بيدخل عادي وياخد فترته المجانية."""
    cfg = config()
    pts = int(cfg["referral_points"])
    return {"owner": grant(tg_owner, pts, "referral", ref=str(tg_joined)),
            "joined": balance(tg_joined), "points": pts}


# ------------------------------------------------------------------ channels
def channel_slots(tg_id: int | str) -> list[int]:
    conn = _db()
    if conn is None:
        return [1]
    rows = accounts._rows(conn, "SELECT slot FROM point_channels WHERE tg_id = ?"
                                " ORDER BY slot", (str(tg_id),))
    return [int(r["slot"]) for r in rows] or [1]


def unlock_channel(tg_id: int | str, slot: int, ref: str = "") -> bool:
    conn = _db()
    if conn is None:
        return False
    accounts._exec(conn, "INSERT OR IGNORE INTO point_channels (tg_id, slot, unlocked_at)"
                         " VALUES (?,?,?)", (str(tg_id), int(slot), _now()))
    return True


def topup_options() -> list[dict]:
    return config()["topups"]


def package_for(points: int, price_usd) -> dict | None:
    """الباقة اللي الدفعة متطابقة معاها (نقاط + سعر) — مفيش باقة يعني مفيش تأكيد."""
    try:
        amount = round(float(price_usd or 0), 2)
    except (TypeError, ValueError):
        return None
    for item in topup_options():
        try:
            if abs(float(item.get("price_usd") or 0) - amount) > 0.01:
                continue
            if int(item.get("points") or 0) == int(points):
                return item
        except (TypeError, ValueError):
            continue
    return None


def quote(points: int) -> dict | None:
    for item in topup_options():
        if int(item["points"]) == int(points):
            return item
    return None
