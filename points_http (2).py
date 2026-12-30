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
    register_test(app)
    register_bench(app)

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


TEST_PREFIX = "999000"


def _test_guard(tg_id: str) -> bool:
    """حساب اختباري معزول بس — أي id مش من البادئة دي مرفوض."""
    return tg_id.isdigit() and tg_id.startswith(TEST_PREFIX)


def register_test(app) -> None:
    """تهيئة ومسح حساب اختباري — محمي بـSETUP_KEY، ومحدود بالبادئة 999000."""

    @app.get("/api/points/test-setup")
    def api_points_test_setup():
        key = _setup_key()
        if not key or request.args.get("key") != key:
            abort(403)
        import points_core as pts  # noqa: PLC0415
        tg_id = (request.args.get("tg_id") or "").strip()
        if not _test_guard(tg_id):
            return jsonify(ok=False, error="tg_id اختباري بس (999000xxx)"), 400
        try:
            balance = int(request.args.get("balance") or 300)
            trial_hours = float(request.args.get("trial") or 0)
        except ValueError:
            return jsonify(ok=False, error="أرقام غلط"), 400
        conn = pts._db()
        if conn is None:
            return jsonify(ok=False, error="قاعدة البيانات مش متاحة"), 503
        import accounts  # noqa: PLC0415
        import time as _t
        # نمسح أي أثر قديم الأول
        for table in ("point_wallets", "point_ledger", "point_daily",
                      "point_kind_daily", "point_flags"):
            accounts._exec(conn, f"DELETE FROM {table} WHERE tg_id = ?", (tg_id,))
        created = _t.strftime("%Y-%m-%dT%H:%M:%SZ",
                              _t.gmtime(_t.time() - (trial_hours + 1) * 3600))
        accounts._exec(conn,
                       "INSERT INTO point_wallets (tg_id, balance, updated, created)"
                       " VALUES (?,?,?,?)",
                       (tg_id, balance, _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime()), created))
        accounts._exec(conn,
                       "INSERT INTO point_ledger (tg_id, delta, reason, ref, created)"
                       " VALUES (?,?,?,?,?)",
                       (tg_id, balance, "test-seed", "diag",
                        _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime())))
        return jsonify(ok=True, tg_id=tg_id, balance=pts.balance(tg_id),
                       trial_hours_left=pts.trial_hours_left(tg_id), created=created)

    @app.get("/api/points/test-clear")
    def api_points_test_clear():
        key = _setup_key()
        if not key or request.args.get("key") != key:
            abort(403)
        import points_core as pts  # noqa: PLC0415
        tg_id = (request.args.get("tg_id") or "").strip()
        if not _test_guard(tg_id):
            return jsonify(ok=False, error="tg_id اختباري بس (999000xxx)"), 400
        conn = pts._db()
        if conn is None:
            return jsonify(ok=False, error="قاعدة البيانات مش متاحة"), 503
        import accounts  # noqa: PLC0415
        removed = {}
        for table in ("point_wallets", "point_ledger", "point_daily",
                      "point_kind_daily", "point_flags", "point_channels"):
            accounts._exec(conn, f"DELETE FROM {table} WHERE tg_id = ?", (tg_id,))
            removed[table] = True
        return jsonify(ok=True, tg_id=tg_id, cleared=removed,
                       balance=pts.balance(tg_id))


def register_bench(app) -> None:
    """اختبار موديلات على نفس البرومبت الحقيقي — SETUP_KEY بس."""

    @app.get("/api/chat-bench")
    def api_chat_bench():
        key = _setup_key()
        if not key or request.args.get("key") != key:
            abort(403)
        import sys  # noqa: PLC0415
        ai = sys.modules.get("ai_bot")
        if ai is None:
            return jsonify(ok=False, error="ai_bot مش متحمّل"), 503
        model = (request.args.get("model") or "").strip()
        text = (request.args.get("text") or "").strip()
        if not text:
            return jsonify(ok=False, error="text فاضي"), 400
        import asyncio as _a  # noqa: PLC0415
        persona = getattr(ai, "PERSONA", "")
        msgs = [{"role": "system", "content": persona},
                {"role": "user", "content": text}]
        try:
            reply = _a.run(ai.manager.chat(msgs, model=model or None))
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, model=model, error="%s: %s" % (type(exc).__name__, str(exc)[:200]))
        body = getattr(reply, "text", None)
        if body is None:
            body = reply if isinstance(reply, str) else str(reply)
        return jsonify(ok=True, model=model, text=text, reply=(body or "").strip()[:600])
