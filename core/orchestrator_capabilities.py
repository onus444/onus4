"""Capability + data-source lifecycle for the orchestrator (mixin).

Single responsibility: everything about "what can the bot do right now, and what
happens when a capability/data source comes online" — the pending-data wishlist,
re-checking sources on startup, bringing self-built capabilities online (and
re-predicting the markets that waited on them), and the startup-ritual census +
health probes.

It is a mixin, not a free-standing object, so these methods keep operating on the
same ``self`` (memory, reporter, niches, config, venue, llm) with byte-identical
behavior — the split is purely about file-level cohesion, not a behavior change.
The orchestrator composes it via inheritance; nothing here is called from outside
the Orchestrator.
"""

from __future__ import annotations

import logging

from config import cfg_get

log = logging.getLogger(__name__)


class CapabilityMixin:
    # Freeform AI source names → registered source ids we can recognize.
    _KNOWN_SOURCE_HINTS = {
        "pandascore": "pandascore", "hltv": "pandascore", "cs2": "pandascore",
        "lichess": "lichess", "chess.com": "chesscom", "chesscom": "chesscom",
        "fide": "lichess",
    }

    def _record_pending_request(self, market_id: str, niche: str,
                                item: dict) -> None:
        """Persist an AI data wishlist item as a pending request, mapping its
        freeform name to a registered source where we can recognize one."""
        what = str(item.get("what", "")).strip()
        if not what:
            return
        low = what.lower()
        source = next((src for hint, src in self._KNOWN_SOURCE_HINTS.items()
                       if hint in low), what)
        try:
            self.memory.record_pending_data_request(
                market_id, source, item.get("why", what) or what, niche=niche)
        except Exception:  # noqa: BLE001 — best-effort persistence
            log.exception("pending request persist failed for %s", market_id)

    def _data_source_available(self, name: str) -> bool:
        """A data source is 'available' if it's registered and its health check
        passes (env var present, endpoint reachable)."""
        from data_sources import get_source
        source = get_source(name)
        if source is None:
            return False
        try:
            return bool(source.health_check().healthy)
        except Exception:  # noqa: BLE001 — a flaky health check ≠ available
            return False

    def _recheck_pending_data(self) -> None:
        """Startup flow: for each pending data request, if its source is now
        configured, announce it and re-run predictions on the followed markets
        that requested it. The 'bring it back on to make the same decisions'
        behavior."""
        if not cfg_get(self.config, "recheck_pending_data_on_startup", True):
            return
        pending = self.memory.get_pending_data_requests()
        if not pending:
            return
        # Group by data source, re-checking each source once.
        by_source: dict[str, list[dict]] = {}
        for req in pending:
            by_source.setdefault(req.get("data_source", ""), []).append(req)
        for source, reqs in by_source.items():
            if not source or not self._data_source_available(source):
                continue
            fulfilled = self.memory.mark_data_request_fulfilled(source)
            niches = {r.get("niche", "") for r in fulfilled if r.get("niche")}
            n_markets = len({r.get("market_id") for r in fulfilled})
            log.info("startup: data source %s now available — re-running %d "
                     "followed markets", source, n_markets)
            self.reporter.ai_human_action_required(
                next(iter(niches), "system") or "system", source,
                f"✅ Data source [{source}] is now available — re-running "
                f"predictions on {n_markets} followed market(s) that requested "
                f"it.")
            for niche_name in niches:
                self._repredict_followed(niche_name)

    # --------------------------------------------- capability re-evaluation
    # Sprint 7 §6: when a capability the bot can BUILD ITSELF comes online
    # (player resolver bootstrapped, TT history backfilled), re-evaluate the
    # markets that were waiting on it. The mechanism is generic: a capability
    # name maps to a build step; markets register as pending; coming online
    # re-predicts them.
    def mark_capability_added(self, name: str, niche: str) -> None:
        """Record a capability as online and re-predict any followed/pending
        markets that were waiting on it, announcing the re-evaluation."""
        self.memory.mark_capability_added(name, niche)
        pending = self.memory.get_pending_capability_markets(name, niche)
        followed = [m["market_id"]
                    for m in self.memory.get_followed_markets(niche)]
        market_ids = set(pending) | set(followed)
        try:
            self.reporter.capability_online(niche, name, len(market_ids))
        except Exception:  # noqa: BLE001 — reporting must not block re-eval
            log.exception("capability_online emit failed")
        self._repredict_followed(niche)
        self.memory.resolve_capability_pending(name, niche)

    def mark_capability_pending(self, name: str, niche: str,
                                market_id: str) -> None:
        self.memory.mark_capability_pending(name, niche, market_id)

    # ------------------------------------------------- startup census/health
    def data_sources_loaded(self) -> list:
        """Every globally-registered data source instance (Sprint 11)."""
        from data_sources import all_sources
        return list(all_sources().values())

    def _check_anthropic_credits(self) -> dict:
        """Minimal probe for Anthropic credit availability. Catches the 400
        'credit balance too low' error explicitly so an exhausted balance is
        surfaced on the dashboard and in the startup embed. Never raises."""
        if not cfg_get(self.config, "ai_enabled", True):
            return {"status": "disabled", "available": None}
        try:
            self.llm.create("credit_probe", max_tokens=1, cache=False,
                            messages=[{"role": "user", "content": "ok"}])
            return {"status": "ok", "available": True}
        except Exception as exc:  # noqa: BLE001 — a probe failure ≠ a crash
            msg = str(exc).lower()
            if "credit balance" in msg or ("400" in msg and "credit" in msg):
                return {"status": "exhausted", "available": False,
                        "error": str(exc)[:200]}
            return {"status": "error", "available": None,
                    "error": str(exc)[:200]}

    def _startup_capability_census(self) -> dict:
        """Step 1 inventory: every capability the system currently has."""
        sources = self.data_sources_loaded()
        return {
            "data_sources": [s.name for s in sources],
            "niches": list(self.niches.keys()),
            "models_by_niche": {
                n: list(getattr(self.niches[n], "models", {}).keys())
                for n in self.niches},
            "ai_orchestrator_enabled": cfg_get(self.config, "ai_enabled", True),
            "web_search_enabled": cfg_get(self.config, "web_search_enabled",
                                          True),
            "anthropic_credits_available": self._check_anthropic_credits(),
            "capabilities_marked_added": self.memory.list_capabilities_added(),
            "discord_webhooks_configured": [
                n for n, w in (cfg_get(self.config, "discord_niche_webhooks",
                                       {}) or {}).items() if w],
            "process_lock_acquired": True,
            "venue": self.venue.name,
            "mode": "LIVE" if self.venue.is_live() else "PAPER",
        }

    def _startup_data_source_health(self) -> dict:
        """Step 2: probe each registered data source with its cheap health
        check. A failed/degraded source is reported, never fatal."""
        results: dict[str, dict] = {}
        for source in self.data_sources_loaded():
            try:
                health = source.health_check()
                status = "healthy" if getattr(health, "healthy", False) \
                    else "degraded"
                results[source.name] = {
                    "status": status,
                    "latency_ms": round(getattr(health, "latency_ms", 0.0), 1),
                    "detail": (getattr(health, "detail", "") or "")[:200],
                }
                log.info("startup: data source %s: %s", source.name, status)
            except Exception as exc:  # noqa: BLE001 — never crash startup
                results[source.name] = {"status": "failed",
                                        "error": str(exc)[:200]}
                log.warning("startup: data source %s: failed (%s)",
                            source.name, exc)
        return results
