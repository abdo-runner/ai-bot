"""One chain over every free video source that actually exists today.

Measured on 30/12/2026 (see pool.json / STATE.md for the raw runs):
  * HF ZeroGPU (one account)  -> works, 2 calls/day, 5s per call
  * public Spaces pool        -> 59 tested, 0 working at the time
  * HF Inference Providers    -> no video endpoint (404 / "model not supported")
  * Pollinations video        -> 401 without a key; docs say video needs paid balance
  * Cloudflare Workers AI     -> video models deprecated/removed
  * Vidu/PixVerse/Kling/...   -> no free video credit on signup
  * fal / Runway / Replicate  -> no free tier

So the chain is honest about the ceiling: it walks the sources in order, skips
the ones that cannot serve video, and stops when the daily quota is spent
rather than inventing capacity (no multi-account farming - one token only).

Add a source by appending to SOURCES and giving it a `call` function; the
runner does health checks, ordering, failure memory and logging for you.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Callable

LEDGER = os.environ.get("VIDEO_CHAIN_LEDGER") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "chain_ledger.json")


@dataclass
class Source:
    name: str
    available: bool
    reason: str = ""                     # why it is unavailable, if it is
    calls_per_day: int | None = None     # measured, not guessed
    seconds_per_call: float | None = None
    call: Callable[..., dict] | None = None
    fails: int = 0


@dataclass
class Chain:
    sources: list[Source] = field(default_factory=list)

    def available(self) -> list[Source]:
        return [s for s in self.sources if s.available and s.call]

    def run(self, image_path: str, prompt: str, seconds: float = 5.0,
            style: str = "realistic") -> dict:
        """Try each available source in order; return the first real clip."""
        tried = []
        for src in self.available():
            if src.fails >= 3:
                tried.append((src.name, "skipped after 3 failures"))
                continue
            t0 = time.time()
            try:
                result = src.call(image_path, prompt, seconds, style)
                if result.get("video"):
                    self._log({"at": self._now(), "source": src.name, "ok": True,
                               "wall": round(time.time() - t0, 1),
                               "seconds": result.get("seconds", seconds)})
                    return {"ok": True, "source": src.name, **result, "tried": tried}
                src.fails += 1
                tried.append((src.name, "no video returned"))
            except Exception as exc:
                src.fails += 1
                msg = f"{type(exc).__name__}: {exc}"[:160]
                tried.append((src.name, msg))
                self._log({"at": self._now(), "source": src.name, "ok": False, "error": msg})
        return {"ok": False, "tried": tried,
                "reason": "no free source could serve a video right now"}

    def capacity(self) -> dict:
        """What the chain can actually deliver today, from measured numbers."""
        total_calls = sum(s.calls_per_day or 0 for s in self.available())
        secs = sum((s.calls_per_day or 0) * (s.seconds_per_call or 0) for s in self.available())
        return {"sources": [s.name for s in self.available()],
                "calls_per_day": total_calls, "seconds_per_day": secs,
                "unavailable": {s.name: s.reason for s in self.sources if not s.available}}

    @staticmethod
    def _now() -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S")

    @staticmethod
    def _log(row: dict) -> None:
        try:
            with open(LEDGER, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass


def build() -> Chain:
    """The real chain, wired to the modules that were measured."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

    sources: list[Source] = []

    # 1. HF ZeroGPU - the only source measured to work, 2 calls/day on one account.
    try:
        import hf_pool

        def hf_call(image_path, prompt, seconds, style):
            return hf_pool.generate(image_path, prompt, seconds, style)

        sources.append(Source(
            name="hf_zerogpu",
            available=True,
            calls_per_day=hf_pool.DAILY_CALLS,
            seconds_per_call=5.0,
            call=hf_call,
        ))
    except Exception as exc:
        sources.append(Source(name="hf_zerogpu", available=False, reason=f"import failed: {exc}"))

    # 2. The public Spaces pool - kept for resilience, measured at 0 working.
    sources.append(Source(
        name="public_spaces_pool",
        available=False,
        reason="59 Spaces tested anonymously: 0 working (quota is per caller, not per Space)",
    ))

    # 3. Everything else, recorded so nobody re-tests it by accident.
    for name, reason in [
        ("hf_inference_providers", "no video endpoint: 404 on /v1/text-to-video, 'model not supported' on providers"),
        ("pollinations_video", "401 without key; docs say video needs paid balance"),
        ("cloudflare_workers_ai", "video models deprecated/removed from the catalog"),
        ("vidu", "no free video credit on signup"),
        ("pixverse", "web-only daily credits; API is prepaid"),
        ("kling", "web-only daily credits; API is prepaid"),
        ("minimax_hailuo", "no free video allowance published"),
        ("fal_runway_replicate", "no free tier"),
    ]:
        sources.append(Source(name=name, available=False, reason=reason))

    return Chain(sources=sources)


if __name__ == "__main__":
    chain = build()
    print(json.dumps(chain.capacity(), indent=1, ensure_ascii=False))


# --------------------------------------------------------------- user-facing
QUOTA_DONE_AR = "حصة الفيديو المجانية النهارده خلصت. تعالى بكرة وهتلاقي حصتك كاملة."
QUOTA_EMPTY_AR = "مفيش مصدر فيديو متاح دلوقتي — هرجعلك أول ما يشتغل."


def serve(image_path: str, prompt: str, seconds: float = 5.0, style: str = "realistic",
          chain: Chain | None = None) -> dict:
    """One call the bot can use directly: a clip, or an honest reason it cannot.

    Never queues the user behind a quota that will not free up today, and never
    promises a video that will not arrive.
    """
    q = quota_status()
    if q.get("left") is not None and q["left"] <= 0:
        return {"ok": False, "kind": "quota_done", "message": QUOTA_DONE_AR}
    chain = chain or build()
    result = chain.run(image_path, prompt, seconds, style)
    if result.get("ok"):
        return {"ok": True, "kind": "video", "video": result["video"],
                "source": result["source"], "wall": result.get("wall")}
    return {"ok": False, "kind": "no_source", "message": QUOTA_EMPTY_AR,
            "tried": result.get("tried", [])}


def quota_status() -> dict:
    """Cheap check the bot can call before queueing anything.

    left = None means "unknown" (hf_pool missing or broken): the gate lets the job
    through and the server renders locally instead of blocking the user.
    """
    try:
        import hf_pool  # noqa: PLC0415
        left = int(hf_pool.calls_left())
        used = int(hf_pool.ledger().get(hf_pool._today(), {}).get("calls", 0))
        limit = int(getattr(hf_pool, "DAILY_CALLS", 2))
    except Exception as exc:  # noqa: BLE001
        return {"left": None, "limit": 0, "used": 0, "known": False,
                "message": "", "error": f"{type(exc).__name__}: {exc}"[:160]}
    return {
        "left": left, "limit": limit, "used": used, "known": True,
        "message": QUOTA_DONE_AR if left <= 0 else "",
    }
