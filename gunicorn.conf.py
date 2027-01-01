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
  PATCH 2 — تسجيل مزوّد LLM7 (مجاني بلا مفتاح) في manager البوت بعد ما يحمّل.
"""


# =====================================================================
# --- PATCH 1: gate probe route ---
# بروب بوابة الاشتراك: بيستبدل قناة الاشتراك و get_chat_member ببدائل،
# مفيش أي نداء تليجرام ولا قاعدة بيانات. بيتشال لما الشحن العادي يرجع.
# =====================================================================


_STATE = {"err": "", "tries": 0}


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

    def _state():
        """حالة طبقة الـpatch: هل PATCH 2 اتطبّق، وهل llm7 مسجّل وجاهز."""
        if not _key_ok():
            return jsonify(ok=False, error="key"), 401
        import sys
        mod = sys.modules.get("ai_bot")
        manager = getattr(mod, "manager", None) if mod else None
        provider = None
        try:
            provider = manager.get("llm7") if manager else None
        except Exception:  # noqa: BLE001
            provider = None
        cfg = {}
        try:
            import admin_panel  # noqa: PLC0415
            cfg = (admin_panel._provider_config() or {}).get("llm7") or {}
            known = [n for n, _l in getattr(admin_panel, "KNOWN_PROVIDERS", ())]
        except Exception:  # noqa: BLE001
            known = []
        forced = None
        if request.args.get("force"):
            try:
                forced = _patch_llm7(mod)
            except Exception as exc:  # noqa: BLE001
                forced = "%s: %s" % (type(exc).__name__, str(exc)[:200])
                _STATE["err"] = forced
            provider = None
            try:
                provider = manager.get("llm7") if manager else None
            except Exception:  # noqa: BLE001
                provider = None
        return jsonify(ok=True, forced=forced, tries=_STATE.get("tries"),
                       err=_STATE.get("err"), bot_loaded=mod is not None,
                       patched=bool(getattr(mod, "_llm7_patched", False)) if mod else False,
                       in_manager=provider is not None,
                       ready=bool(provider.ready()) if provider else False,
                       model=getattr(provider, "model", "") if provider else "",
                       config=cfg, admin_known_has_llm7="llm7" in known)

    app.add_url_rule("/api/selftest/gateprobe", "api_selftest_gateprobe", _view, methods=["GET"])
    app.add_url_rule("/api/selftest/patchstate", "api_selftest_patchstate", _state, methods=["GET"])

    # --- PATCH 2 بيتشغّل في الخلفية أول ما البوت يحمّل ---
    def _wait_and_patch():
        import sys
        import traceback
        for _ in range(600):
            try:
                _STATE["tries"] = int(_STATE.get("tries") or 0) + 1
                if _patch_llm7(sys.modules.get("ai_bot")):
                    _STATE["err"] = ""
                    return
            except Exception as exc:  # noqa: BLE001
                _STATE["err"] = "%s: %s | %s" % (
                    type(exc).__name__, str(exc)[:200],
                    traceback.format_exc().splitlines()[-2][:200])
            time.sleep(0.5)

    try:
        threading.Thread(target=_wait_and_patch, daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


# =====================================================================
# --- PATCH 2: llm7 provider ---
# بيسجّل مزوّد LLM7 (مجاني بلا مفتاح) في manager البوت بعد ما البوت يحمّل،
# وبيخليه مقفول افتراضيًا لحد ما الأدمن يفعّله من اللوحة.
# السبب إنه هنا مش في ai_bot_final2.py: الملف ده كبير (343 كيلو) مش بيتعدّل
# من ويب إيديتور. بيتشال لما الشحن العادي يرجع.
# =====================================================================

NEW_PROVIDERS = {"llm7"}


def _patch_llm7(mod):
    """idempotent: بيرجّع True لو الـpatch متطبّق (جديد أو من قبل)."""
    if mod is None or getattr(mod, "_llm7_patched", False):
        return bool(mod is not None and getattr(mod, "_llm7_patched", False))
    base = getattr(mod, "ExtraProvider", None)
    manager = getattr(mod, "manager", None)
    extra = getattr(mod, "extra_providers", None)
    if base is None or manager is None or extra is None:
        return False

    mod.NEW_PROVIDERS = set(NEW_PROVIDERS)

    def provider_enabled(name):
        item = (getattr(mod, "PROVIDER_CONFIG", {}) or {}).get(name) or {}
        return bool(item.get("enabled", name not in NEW_PROVIDERS))

    mod.provider_enabled = provider_enabled

    class KeylessProvider(base):
        """مزوّد بيشتغل من غير مفتاح — جاهزيته من إعدادات الأدمن مش من المفتاح."""

        requires_key = False

        def ready(self):
            return provider_enabled(self.name)

    KeylessProvider.__name__ = "KeylessProvider"
    mod.KeylessProvider = KeylessProvider

    llm7 = KeylessProvider("llm7", "LLM7 (مجاني بلا مفتاح)",
                           "https://api.llm7.io/v1/chat/completions",
                           "mistral-Nemo-Instruct-2407", "LLM7_API_KEY")
    mod.llm7 = llm7

    if not any(getattr(p, "name", "") == "llm7" for p in extra):
        extra.append(llm7)
    try:
        manager.providers[llm7.name] = llm7
    except Exception:  # noqa: BLE001
        pass

    # يظهر في اللوحة: KNOWN_PROVIDERS في admin_panel + إعداد مقفول افتراضيًا
    try:
        import admin_panel  # noqa: PLC0415
        known = tuple(getattr(admin_panel, "KNOWN_PROVIDERS", ()))
        if "llm7" not in [n for n, _l in known]:
            admin_panel.KNOWN_PROVIDERS = known + (("llm7", "LLM7 (مجاني بلا مفتاح)"),)
        cfg = admin_panel._provider_config() or {}
        if "llm7" not in cfg:
            cfg["llm7"] = {"enabled": False, "model": "", "priority": 100}
            admin_panel._kv_put("config:providers", __import__("json").dumps(cfg, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        pass
    try:
        if hasattr(mod, "load_provider_config"):
            mod.load_provider_config()
    except Exception:  # noqa: BLE001
        pass

    mod._llm7_patched = True
    return True


try:
    _install_probe()
except Exception:  # noqa: BLE001
    pass
