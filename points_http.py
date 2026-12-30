"""تشخيص النقاط — endpoint محمي بـSETUP_KEY، dry-run افتراضي.

GET /api/points/check?key=SETUP_KEY&tg_id=123&kind=image&apply=0
  kind: image | video | file | app | channel | channel_daily
  apply=1  → يخصم فعلًا
  apply=0  → dry-run: يحسب بس وميخصمش (الافتراضي)

بيرجّع JSON فيه: الرصيد قبل، التكلفة، الرصيد بعد (لو اتخصم)، الحد اليومي،
عدّاد النوع، وحالة الفترة المجانية، ولو اترفض: سبب الرفض.
"""
from __future__ import annotations

import os

from flask import abort, jsonify, request

KINDS = ("image", "video", "file", "app", "channel", "channel_daily")


def _setup_key() -> str:
    return (os.environ.get("SETUP_KEY") or "").strip()


def register(app) -> None:
    @app.get("/api/points/check")
    def api_points_check():
        key = _setup_key()
        if not key or request.args.get("key") != key:
            abort(403)
        try:
            import points_core as pts  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="points_core: %s" % type(exc).__name__), 500
        tg_id = (request.args.get("tg_id") or "").strip()
        kind = (request.args.get("kind") or "").strip()
        apply = (request.args.get("apply") or "0").strip() in ("1", "true", "yes")
        if not tg_id or kind not in KINDS:
            return jsonify(ok=False, error="tg_id أو kind ناقص/غلط",
                           kinds=list(KINDS)), 400
        cfg = pts.config()
        before = pts.balance(tg_id)
        st = pts.state(tg_id)
        ok, info = pts.can_spend(tg_id, kind)
        cost = int(info.get("cost") or 0)
        kind_used = pts.kind_today(tg_id, kind)
        kind_cap = int(cfg.get("cap_%s_day" % kind, 0) or 0)
        out = {
            "ok": True,
            "tg_id": tg_id,
            "kind": kind,
            "apply": apply,
            "balance_before": before,
            "cost": cost,
            "allowed": ok,
            "reason": info.get("reason"),
            "trial_hours_left": pts.trial_hours_left(tg_id),
            "daily_cap": st["daily_cap"],
            "daily_used": st["daily_used"],
            "daily_left": st["daily_left"],
            "kind_used_today": kind_used,
            "kind_cap_today": kind_cap,
            "mode": st["mode"],
        }
        if not ok:
            out["balance_after"] = before
            out["would_charge"] = 0
            return jsonify(out)
        if not apply:
            out["balance_after"] = before - cost
            out["would_charge"] = cost
            out["dry_run"] = True
            return jsonify(out)
        done, after_info = pts.spend(tg_id, kind, ref="diag")
        out["charged"] = bool(done)
        out["balance_after"] = pts.balance(tg_id)
        out["kind_used_after"] = pts.kind_today(tg_id, kind)
        out["daily_used_after"] = pts.spent_today(tg_id)
        if not done:
            out["reason"] = after_info.get("reason")
        return jsonify(out)
