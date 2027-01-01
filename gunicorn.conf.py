"""gunicorn.conf.py — إعدادات gunicorn + طبقة patch مؤقتة (monkey-patch مقصود).

ليه الملف ده موجود:
  عشان نضيف حاجات من غير ما نعدّل ملفات كبيرة (app.py ≈ 296 كيلو،
  ai_bot_final2.py ≈ 343 كيلو) من ويب إيديتور جيتهاب — التعديل على ملفات
  بالحجم ده مش ممكن لصقها، ومفيش تحكم في مؤشر الكتابة جوه المحرر.

إزاي بيشتغل:
  جيكورن بيقرا الملف ده في الـmaster قبل الـfork، والـworker بيستورد app بعد
  كده — فالباتش بيتحط قبل إنشاء التطبيق. (اتأكدنا عمليًا: الراوت ظهر بعد
  الديبلوي وبيرد 200 من غير أي تعديل في app.py.)

إيه اللي مش موجود فيه:
  مفيش أي إعداد gunicorn هنا. كل الإعدادات من startCommand في render.yaml،
  والـCLI بيكسب دايمًا، فمفيش خطر إن الملف يغيّر طريقة التشغيل.

امتى بيتشال:
  أول ما يبقى عندنا طريق شحن عادي (توكن بيكتب على الريبو)، الملف ده بيتحذف
  وكل البلوكات اللي تحت بتتشال معاه.

البلوكات:
  PATCH 1 — راوت /api/selftest/gateprobe (mock بالكامل، محمي بمفتاح الخدمة).
"""


# =====================================================================
# --- PATCH 1: gate probe route ---
# بروب بوابة الاشتراك: بيستبدل قناة الاشتراك و get_chat_member ببدائل،
# مفيش أي نداء تليجرام ولا قاعدة بيانات. بيتشال لما الشحن العادي يرجع.
# =====================================================================


def _install_probe():
    try:
        import flask
    except Exception:  # noqa: BLE001
        return
    if getattr(flask.Flask, "_zakai_probe_installed", False):
        return
    _orig = flask.Flask.__init__

    def _patched(self, *args, **kwargs):
        _orig(self, *args, **kwargs)
        try:
            _add_route(self)
        except Exception:  # noqa: BLE001
            pass

    flask.Flask.__init__ = _patched
    flask.Flask._zakai_probe_installed = True


def _add_route(app):
    import asyncio
    import os
    import threading
    import time

    from flask import jsonify, request

    if any(getattr(r, "rule", "") == "/api/selftest/gateprobe" for r in app.url_map.iter_rules()):
        return

    CHAN = [{"id": "-1001234567890", "title": "قناة فحص", "handle": "testchan"}]

    def _key_ok():
        expected = (os.environ.get("WEB_API_KEY") or "").strip()
        return not expected or (request.args.get("key") or "").strip() == expected

    async def _case(ai, bot, status, member_flag, mode):
        orig_mjc = getattr(ai, "must_join_channels", None)
        orig_save = getattr(ai, "must_join_save", None)
        orig_member = bot.get_chat_member
        calls = {"n": 0}

        async def fake(chat_id, user_id, *args, **kwargs):
            calls["n"] += 1
            if mode == "error":
                raise RuntimeError("simulated network failure")
            m = type("FakeMember", (), {})()
            m.status = status
            m.is_member = member_flag
            return m

        ai.must_join_channels = lambda: list(CHAN)
        ai.must_join_save = lambda _c=None: True
        bot.get_chat_member = fake
        out = {"status": status, "member": bool(member_flag), "mode": mode or "ok"}
        try:
            ai._JOIN_CACHE.clear()
            t0 = time.time()
            ok, missing, unknown = await ai._joined_all(bot, 999000111)
            out.update({"joined": bool(ok), "missing": len(missing),
                        "unknown": bool(unknown), "calls": calls["n"],
                        "ms": int((time.time() - t0) * 1000)})
        finally:
            if orig_mjc is not None:
                ai.must_join_channels = orig_mjc
            if orig_save is not None:
                ai.must_join_save = orig_save
            bot.get_chat_member = orig_member
            ai._JOIN_CACHE.pop(999000111, None)
        return out

    async def _fast_case(ai, bot):
        """الفحص اللي مش بيعطّل الرد: أول نداء بيفوت فورًا، والتاني بياخد المتكاش."""
        orig_mjc = getattr(ai, "must_join_channels", None)
        orig_member = bot.get_chat_member
        calls = {"n": 0}

        async def fake(chat_id, user_id, *args, **kwargs):
            calls["n"] += 1
            m = type("FakeMember", (), {})()
            m.status = "left"
            m.is_member = False
            return m

        ai.must_join_channels = lambda: list(CHAN)
        bot.get_chat_member = fake
        out = {}
        try:
            ai._JOIN_CACHE.clear()
            t0 = time.time()
            first = await ai._joined_all_fast(bot, 999000111)
            out["first_ms"] = int((time.time() - t0) * 1000)
            out["first"] = [bool(first[0]), len(first[1])]
            await asyncio.sleep(0.4)
            t1 = time.time()
            second = await ai._joined_all_fast(bot, 999000111)
            out["second_ms"] = int((time.time() - t1) * 1000)
            out["second"] = [bool(second[0]), len(second[1])]
            out["calls_total"] = calls["n"]
            hit = ai._JOIN_CACHE.get(999000111)
            out["cached"] = [bool(hit[1]), len(hit[2])] if hit else None
        finally:
            if orig_mjc is not None:
                ai.must_join_channels = orig_mjc
            bot.get_chat_member = orig_member
            ai._JOIN_CACHE.pop(999000111, None)
        return out

    async def _run_all(ai, bot):
        cases = [
            ("creator", True, ""),
            ("member", True, ""),
            ("administrator", True, ""),
            ("restricted", True, ""),
            ("restricted", False, ""),
            ("left", False, ""),
            ("kicked", False, ""),
            ("member", True, "error"),
        ]
        rows = []
        for status, flag, mode in cases:
            try:
                rows.append(await asyncio.wait_for(_case(ai, bot, status, flag, mode), 8))
            except Exception as exc:  # noqa: BLE001
                rows.append({"status": status, "member": flag, "mode": mode or "ok",
                             "error": "%s: %s" % (type(exc).__name__, str(exc)[:80])})
        try:
            rows.append(dict(await asyncio.wait_for(_fast_case(ai, bot), 10), case="fast_cache"))
        except Exception as exc:  # noqa: BLE001
            rows.append({"case": "fast_cache",
                         "error": "%s: %s" % (type(exc).__name__, str(exc)[:80])})
        return rows

    def _view():
        if not _key_ok():
            return jsonify(ok=False, error="key"), 401
        try:
            import app as A
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="app: %s" % exc), 500
        bot = A._holder.get("bot")
        loop = A._holder.get("loop")
        ai = A._holder.get("ai")
        if bot is None or loop is None or ai is None:
            return jsonify(ok=False, error="not ready"), 503
        status = (request.args.get("status") or "member").strip()
        member_flag = (request.args.get("member") or "") in ("1", "true", "yes")
        mode = (request.args.get("mode") or "").strip()
        try:
            if (request.args.get("case") or "") == "all":
                rows = asyncio.run_coroutine_threadsafe(
                    asyncio.wait_for(_run_all(ai, bot), 60), loop).result(timeout=70)
                return jsonify(ok=True, cases=rows)
            res = asyncio.run_coroutine_threadsafe(
                asyncio.wait_for(_case(ai, bot, status, member_flag, mode), 10),
                loop).result(timeout=15)
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="%s: %s" % (type(exc).__name__, str(exc)[:120])), 502
        return jsonify(ok=True, **res)

    app.add_url_rule("/api/selftest/gateprobe", "api_selftest_gateprobe", _view, methods=["GET"])

    def _crypto():
        """فحص تشفير أسرار الأدمن على السيرفر الحقيقي: v2 + منع التلاعب + قراءة القديم."""
        if not _key_ok():
            return jsonify(ok=False, error="key"), 401
        import base64 as _b64
        import secrets as _secrets
        try:
            import admin_panel  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            return jsonify(ok=False, error="admin_panel: %s" % exc), 500
        value = "probe-" + _secrets.token_hex(4)
        name = "probe:crypto"
        old = "legacy-" + _secrets.token_hex(4)
        out = {}
        try:
            admin_panel.secret_put(name, value)
            raw = admin_panel._kv_get("secret:" + name) or ""
            out["format_v2"] = raw.startswith("v2:")
            out["roundtrip"] = admin_panel.secret_get(name) == value
            parts = raw.split(":")
            if len(parts) == 4:
                ct = bytearray(_b64.b64decode(parts[2].encode()))
                if ct:
                    ct[0] ^= 1
                bad = ":".join([parts[0], parts[1], _b64.b64encode(bytes(ct)).decode(), parts[3]])
                admin_panel._kv_put("secret:" + name + ":tamper", bad)
                out["tamper_rejected"] = admin_panel.secret_get(name + ":tamper") == ""
            else:
                out["tamper_rejected"] = False
            key = admin_panel._secret_cipher()
            blob = bytes(b ^ key[i % len(key)] for i, b in enumerate(old.encode()))
            admin_panel._kv_put("secret:" + name + ":legacy", _b64.b64encode(blob).decode())
            out["legacy_readable"] = admin_panel.secret_get(name + ":legacy") == old
        except Exception as exc:  # noqa: BLE001
            out["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
        finally:
            for suffix in ("", ":tamper", ":legacy"):
                try:
                    admin_panel._exec("DELETE FROM key_values WHERE key = ?", ("secret:" + name + suffix,))
                except Exception:  # noqa: BLE001
                    pass
        return jsonify(ok=True, **out)

    app.add_url_rule("/api/selftest/cryptocheck", "api_selftest_cryptocheck", _crypto, methods=["GET"])



try:
    _install_probe()
except Exception:  # noqa: BLE001
    pass
