"""Plans, limits and channels for the ZakAI site.

Everything money-related lives in config (Turso KeyValue `config:plans`) so prices
and limits change without a deploy. No payment gateway is wired yet: the flags
exist and stay off until the owner brings his accounts.

Keys used:
  config:plans      -> JSON plan config (see DEFAULT_PLANS)
  sub:<email>       -> {"plan": "free"|"extra3", "extra_per_platform": 0, "active_until": ts, "status": "active"|"expired"}
  channels:<email>  -> [{"id", "platform", "name", "url", "created"}]
  request:<email>   -> {"plan", "at", "status": "pending"}
"""
from __future__ import annotations

import json
import secrets
import time

PLATFORMS = ("youtube", "facebook", "tiktok")

DEFAULT_PLANS = {
    "free_per_platform": 1,
    "max_total": 25,
    "extra_plans": [
        {"id": "extra3", "per_platform": 1, "price_egp": 100, "price_usd": 5, "days": 30,
         "label_en": "3 extra channels", "label_ar": "٣ قنوات زيادة"},
    ],
    "payments": {"paypal": False, "vodafone_cash": False, "binance": False},
}


def _kv():
    from site_pages import _kv_get, _kv_put  # noqa: PLC0415
    return _kv_get, _kv_put


def plans() -> dict:
    get, _put = _kv()
    raw = get("config:plans")
    cfg = json.loads(json.dumps(DEFAULT_PLANS))
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key == "extra_plans" and isinstance(value, list) and value:
                cfg["extra_plans"] = value
            elif key == "payments" and isinstance(value, dict):
                cfg["payments"].update(value)
            elif key in ("free_per_platform", "max_total"):
                try:
                    cfg[key] = int(value)
                except (TypeError, ValueError):
                    pass
    return cfg


def plan_by_id(plan_id: str) -> dict | None:
    for plan in plans()["extra_plans"]:
        if plan.get("id") == plan_id:
            return plan
    return None


def sub_get(email: str) -> dict:
    get, _put = _kv()
    rec = get(f"sub:{email}") or {}
    extra = int(rec.get("extra_per_platform") or 0)
    until = float(rec.get("active_until") or 0)
    active = bool(extra) and until > time.time()
    return {"plan": rec.get("plan") or "free", "extra_per_platform": extra if active else 0,
            "active_until": until, "active": active,
            "status": "active" if active else "free"}


def sub_set(email: str, plan_id: str, days: int = 30) -> dict:
    _get, put = _kv()
    plan = plan_by_id(plan_id)
    extra = int(plan.get("per_platform", 1)) if plan else 0
    rec = {"plan": plan_id, "extra_per_platform": extra,
           "active_until": time.time() + days * 86400, "status": "active",
           "set_at": int(time.time())}
    put(f"sub:{email}", rec)
    return rec


def sub_clear(email: str) -> dict:
    _get, put = _kv()
    rec = {"plan": "free", "extra_per_platform": 0, "active_until": 0, "status": "free",
           "set_at": int(time.time())}
    put(f"sub:{email}", rec)
    return rec


def channels_get(email: str) -> list:
    get, _put = _kv()
    raw = get(f"channels:{email}")
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        return raw["items"]
    return []


def channels_put(email: str, items: list) -> bool:
    _get, put = _kv()
    return put(f"channels:{email}", {"items": items})


def limits(email: str) -> dict:
    cfg = plans()
    sub = sub_get(email)
    per = int(cfg["free_per_platform"]) + int(sub["extra_per_platform"])
    return {"per_platform": per, "max_total": int(cfg["max_total"]), "sub": sub, "cfg": cfg}


def usage(items: list) -> dict:
    out = {p: 0 for p in PLATFORMS}
    for item in items:
        platform = item.get("platform")
        if platform in out:
            out[platform] += 1
    out["total"] = len(items)
    return out


def can_add(email: str, platform: str) -> tuple[bool, str]:
    if platform not in PLATFORMS:
        return False, "unknown platform"
    info = limits(email)
    items = channels_get(email)
    counts = usage(items)
    if counts["total"] >= info["max_total"]:
        return False, f"max {info['max_total']} channels"
    if counts[platform] >= info["per_platform"]:
        return False, f"limit {info['per_platform']} per platform"
    return True, ""


def next_slot(items: list) -> int:
    """أول ساعة فاضية في اليوم (٠-٢٣) عشان القنوات تتوزّع مش كلها في نفس الدقيقة."""
    used = {int(c.get("slot_hour", -1)) for c in items}
    for hour in range(24):
        if hour not in used:
            return hour
    return len(items) % 24


def add_channel(email: str, platform: str, name: str, url: str,
                content_type: str = "") -> tuple[bool, str]:
    ok, reason = can_add(email, platform)
    if not ok:
        return False, reason
    items = channels_get(email)
    items.append({"id": secrets.token_hex(4), "platform": platform, "name": name[:80],
                  "url": url[:200], "created": int(time.time()),
                  "content_type": (content_type or "islamic")[:24],
                  "slot_hour": next_slot(items), "slot_minute": 0})
    saved = channels_put(email, items)
    _index_add(email)
    return saved, ""


def _index_get() -> list:
    get, _put = _kv()
    raw = get("channels:index") or {}
    items = raw.get("items") if isinstance(raw, dict) else None
    return items if isinstance(items, list) else []


def _index_put(items: list) -> bool:
    _get, put = _kv()
    return put("channels:index", {"items": items})


def _index_add(email: str) -> None:
    items = _index_get()
    if email not in items:
        items.append(email)
        _index_put(items)


def _index_drop(email: str) -> None:
    items = [e for e in _index_get() if e != email]
    _index_put(items)


def all_accounts() -> list:
    return _index_get()


def active_channels() -> list:
    """[(email, channel)] للقنوات اللي في حدود الباقة بس (اللي وقفتها الباقة متتحطش في الطابور)."""
    out = []
    for email in all_accounts():
        items = channels_get(email)
        info = limits(email)
        allowed = info["per_platform"]
        counts = {}
        for item in items:
            platform = item.get("platform")
            counts[platform] = counts.get(platform, 0) + 1
            if counts[platform] <= allowed and counts.get("_total", 0) < info["max_total"]:
                out.append((email, item))
            counts["_total"] = counts.get("_total", 0) + 1
    return out


def remove_channel(email: str, channel_id: str) -> bool:
    items = [c for c in channels_get(email) if c.get("id") != channel_id]
    saved = channels_put(email, items)
    if not items:
        _index_drop(email)
    return saved


def request_upgrade(email: str, plan_id: str) -> bool:
    _get, put = _kv()
    return put(f"request:{email}", {"plan": plan_id, "at": int(time.time()), "status": "pending"})
