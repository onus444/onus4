"""Main loop: scan → quant predict → AI orchestrate → edge → Guardian →
execute → ledger → (periodically) feedback.

The orchestrator owns wiring, not logic: every decision lives in the layer
responsible for it, which is what keeps new niches/sources/venues drop-in.
"""

from __future__ import annotations

import logging
import os
import time

from config import cfg_get
from core.guardian import Guardian
from core.heartbeat import LivenessHeartbeat
from core.scheduler import Scheduler
from core.startup_ritual import StartupRitual
from core.settlement_poller import SettlementPoller
from data_sources import register_source
from data_sources.chesscom import ChessComSource
from data_sources.esports_hltv import EsportsSource
from data_sources.espn_api import ESPNSource
from data_sources.kalshi_catalog import KalshiCatalogSource
from data_sources.lichess import LichessSource
from data_sources.mlb_stats_api import MLBStatsAPISource
from data_sources.open_meteo import OpenMeteoSource
from data_sources.pybaseball_source import PyBaseballSource
from data_sources.odds.kalshi_odds import KalshiOddsSource
from data_sources.odds.polymarket_odds import PolymarketOddsSource
from data_sources.pandascore import PandaScoreSource
from audit.auditor import AuditorAI
from audit.web_search import WebSearch
from discovery.market_discovery import DiscoveryCoordinator
from discovery.market_prioritizer import (MarketPrioritizer, PortfolioRotation,
                                          ScoredMarket, _hours_to_close)
from discovery.niche_market_matcher import NicheMarketMatcher
from edge.edge_engine import EdgeEngine
from engine.ai_orchestrator import AIOrchestrator
from engine.decision_maker import DecisionMaker
from engine.llm_budget import LLMBudget
from engine.llm_client import LLMClient
from engine.quant import QuantEngine
from niches.registry import build_discoveries, build_niches
from reporting.discord_reporter import DiscordReporter
from store.feedback import FeedbackLoop
from store.ledger import Ledger
from store.market_memory import MarketMemory
from venues.base import Market, Order, OrderStatus, Venue
from venues.paper import PaperVenue

log = logging.getLogger(__name__)


class Orchestrator:
    def __init__(self, config, venue: Venue | None = None) -> None:
        self.config = config
        self.ledger = Ledger(cfg_get(config, "ledger_path", "onus4_ledger.sqlite"))

        # Data sources register globally so niches and the AI orchestrator
        # can resolve them by name.
        self.kalshi_odds = register_source(KalshiOddsSource(config))
        self.catalog = register_source(KalshiCatalogSource(config))
        register_source(PolymarketOddsSource(config))
        register_source(LichessSource())
        register_source(ChessComSource())
        register_source(EsportsSource())
        register_source(PandaScoreSource(config))

        # Sprint 3: persistent market memory + discovery layer.
        self.memory = MarketMemory(cfg_get(config, "memory_path",
                                           "onus4_memory.sqlite"))
        # Sprint 12: mirror WARNING+ log records into recent_errors so the
        # /activity dashboard's errors/warnings stream has a source. Best-effort
        # install — a logging-bridge failure must never stop the orchestrator.
        try:
            from store.error_logging import install_recent_error_logging
            install_recent_error_logging(
                self.memory,
                max_rows=cfg_get(config, "recent_errors_max_rows", 1000))
        except Exception:  # noqa: BLE001 — observability is never load-bearing
            log.exception("failed to install recent-error logging")
        # Sprint 16: ONE shared, cache-aware model client. Owns model selection
        # by role (tiering: research->Sonnet, trivial jobs->Haiku, audit->Opus)
        # and prompt caching. Injected into every AI subsystem so model policy
        # and caching live in a single place (SRP).
        self.llm = LLMClient(config)
        # Log the resolved slug per role at startup so a mistyped/unavailable
        # model is visible immediately instead of failing silently per-call.
        try:
            from config.model_policy import model_for
            log.info(
                "model tiers resolved: research=%s decision=%s discovery=%s "
                "web_search=%s audit=%s credit_probe=%s",
                model_for(config, "research"), model_for(config, "decision"),
                model_for(config, "discovery"), model_for(config, "web_search"),
                model_for(config, "audit"), model_for(config, "credit_probe"))
        except Exception:  # noqa: BLE001 — logging must never block startup
            log.exception("failed to log resolved model tiers")
        self.matcher = NicheMarketMatcher(config, llm=self.llm)

        # Sprint 13: MLB Stats API (free, no key). Registered after memory so the
        # source can read/cache through it, and before build_niches so the MLB
        # niche resolves it by name. Degrades cleanly (healthy=False, empty
        # results) when the MLB-StatsAPI library isn't installed.
        if cfg_get(config, "enable_mlb", True):
            register_source(MLBStatsAPISource(self.memory, config))

        # Sprint 14: three generic, keyless enrichment sources. They live in the
        # global registry (so the census/health probes and the AI's fetch_data
        # tool see them) and are reused by any future outdoor/multi-sport niche;
        # the MLB niche wires all three densely. Each degrades cleanly when
        # unreachable or (pybaseball) uninstalled. Gated by their config flags.
        if cfg_get(config, "open_meteo_enabled", True):
            register_source(OpenMeteoSource(config))
        if cfg_get(config, "espn_api_enabled", True):
            register_source(ESPNSource(config))
        if cfg_get(config, "pybaseball_enabled", True):
            register_source(PyBaseballSource(config))

        self.niches = build_niches(config)
        # Sprint 15: the data-normalization layer. Built once here — after all
        # data sources are registered above — and injected into every niche so
        # models consume canonical shapes (TeamStats/PlayerStats/...) with
        # explicit empty reasons rather than raw source dicts. A disabled/absent
        # source resolves to a normalizer that reports empty_reason='disabled'.
        from data_normalization.registry import build_normalizers
        self.normalizers = build_normalizers()
        # Inject memory + normalizers so niches can read learnings/history and
        # canonical data at predict time.
        for niche in self.niches.values():
            niche.memory = self.memory
            niche.normalizers = self.normalizers
        self.discoveries = build_discoveries(config, matcher=self.matcher,
                                             memory=self.memory)

        self.quant = QuantEngine()
        self.reporter = DiscordReporter(config)
        # Sprint 4: shared LLM budget — the credit-burn guard. It posts a single
        # WARN to the system channel when the daily cap is hit.
        self.llm_budget = LLMBudget(
            config,
            on_halt=lambda st: self.reporter.llm_budget_halted(st),
            on_warn=lambda st: self.reporter.llm_budget_warning(st))
        # The controlled web-search wrapper (rate limits + purpose enforcement +
        # TTL cache). Built ONCE here and shared by both consumers — the
        # per-prediction AI orchestrator and the hourly auditor — so there is a
        # single rate limiter, a single cache, and one truth. Disabled wholesale
        # when web_search_enabled is off (components degrade to "no search").
        self.web_search = WebSearch(None, self.memory, config, llm=self.llm)
        self.ai = AIOrchestrator(config, memory=self.memory,
                                 budget=self.llm_budget,
                                 web_search=self.web_search, llm=self.llm)
        # Sprint 9: the self-improvement layer. A SEPARATE LLM budget (its own
        # ceilings via the audit_* config keys) so the hourly auditor can't
        # starve the prediction loop or be starved by it. The auditor reads
        # memory + ledger, observes-only, and writes only suggestions. It shares
        # the single WebSearch instance built above.
        self.audit_budget = LLMBudget(
            config,
            budget_key="audit_llm_daily_budget_usd",
            calls_day_key="audit_llm_max_calls_per_day",
            calls_cycle_key="audit_llm_max_calls_per_cycle",
            default_budget=5.00, default_calls_day=100, default_calls_cycle=40)
        self.auditor = AuditorAI(None, self.memory, self.ledger,
                                 self.web_search, self.audit_budget, config,
                                 llm=self.llm)
        # The discovery decision lives in the coordinator, not here (wiring).
        # Niches are handed in so the coordinator can read each one's
        # scope_definition for the strict series-classification prompt.
        self.discovery = DiscoveryCoordinator(
            self.catalog, self.discoveries, self.memory, matcher=self.matcher,
            reporter=self.reporter, config=config, budget=self.llm_budget,
            niches=self.niches)
        # Sprint 5: rank discovered markets so only the top-N per niche get the
        # full prediction + AI researcher pipeline ("deep, not wide").
        self.prioritizer = MarketPrioritizer(config, memory=self.memory)
        # Sprint 11 §C: mid-session portfolio rotation. Niche-agnostic, score-
        # based: a new high-scoring market can displace a lower-scoring follow
        # (never one with a recent unresolved decision or one closing soon).
        self.rotation = PortfolioRotation(self.memory, config)
        # Sprint 10 §A: crystallizes rolling predictions into definitive,
        # immutable decision snapshots (the unit of track-record analysis). Pure
        # logic lives in engine/decision_maker; the orchestrator only schedules it
        # and assembles the prediction view from the ledger + memory.
        self.decision_maker = DecisionMaker(self.memory, config)
        self.edge = EdgeEngine(config)
        self.guardian = Guardian(config, self.ledger, reporter=self.reporter)
        self.feedback = FeedbackLoop(self.ledger, config)
        self.settlement_poller = SettlementPoller()
        self._last_scan_at: dict[str, float] = {}
        self._last_final_brier: dict[str, float] = {}
        # Sprint 12: the current published phase, mirrored in-process so the 10s
        # command poll can re-publish it (a liveness heartbeat) during the idle
        # gap between scans without re-deriving the label.
        self._phase = "starting"
        self._phase_detail: dict = {}
        # Latest discovery results per niche; populated by _discovery_pass.
        self._discovered: dict[str, list] = {}
        self._scan_count = 0
        # Daily-summary accumulator: niche -> list of this day's scan stats.
        # Rolled up once per day at midnight CT (replaces the hourly rollup) and
        # cleared after each daily summary fires.
        self._rollup_acc: dict[str, list[dict]] = {}
        # CT date of the last daily summary; None until the first scheduler check
        # establishes the baseline (so the first summary fires at the next
        # midnight-CT rollover, not immediately on startup).
        self._last_daily_summary_date: str | None = None
        # Sprint 8: soft pause + per-niche disable, both driven by dashboard
        # commands. Graceful — the scheduler keeps running; scans just no-op.
        self._paused = False
        self._disabled_niches: set[str] = set()
        # Sprint 13: hydrate the in-session disabled set from the persistent
        # niche_status table so a niche toggled off in a prior session stays off
        # across restarts (and the dashboard snapshot reflects it immediately).
        try:
            for st in self.memory.list_niche_statuses():
                if not st.get("enabled"):
                    self._disabled_niches.add(st["niche"])
        except Exception:  # noqa: BLE001 — a missing table ≠ a dead orchestrator
            log.exception("startup: niche_status hydration failed")
        # Background bootstrap daemon threads (launched in run_forever, never in
        # __init__ — see _start_background_bootstraps). Kept only so a future
        # introspection/shutdown can find them; they're daemons either way.
        self._bootstrap_threads: list = []

        if venue is not None:
            self.venue = venue
        else:
            name = cfg_get(config, "default_venue", "paper")
            if name == "kalshi":
                from venues.kalshi import KalshiVenue
                self.venue = KalshiVenue(config)
            else:
                self.venue = PaperVenue(config, odds_source=self.kalshi_odds)

        if self.venue.is_live():
            # Loud, unmissable, logged. Reaching this line requires the
            # config flag; actually trading also requires the env var.
            log.critical("=" * 60)
            log.critical("LIVE VENUE SELECTED: %s — real money at risk",
                         self.venue.name)
            log.critical("=" * 60)
            self.ledger.record_guardian_event("live_venue_selected",
                                              {"venue": self.venue.name})

    # --------------------------------------------------------- discovery
    def _discovery_pass(self) -> dict[str, list]:
        """Run series-first discovery via the coordinator.

        Returns ``{niche_name: list[DiscoveredMarket]}``. The coordinator owns
        the discovery decision (which series belong to each niche, which markets
        to claim), caches classifications in memory, and emits the
        the single ``discovery_complete`` summary embed (Sprint 5 — no
        per-market embeds). The orchestrator just records the result so scanning
        knows what to price.
        """
        results = self.discovery.discover()
        self._discovered = {niche: res.markets for niche, res in results.items()}
        return self._discovered

    def _market_from_discovered(self, d) -> Market:
        return Market(
            market_id=d.market_id,
            venue=self.venue.name,
            title=d.title,
            niche_hint=d.category,
            yes_bid=d.yes_bid,
            yes_ask=d.yes_ask,
            volume=d.volume,
            close_time=_parse_close(d.closes_at),
            raw={"discovered": True, "metadata": d.metadata,
                 "series_ticker": d.series_ticker,
                 "event_ticker": d.event_ticker},
        )

    # --------------------------------------------------------- prioritize
    def _prioritized_markets(self, niche_name: str, niche) -> list[Market]:
        """The markets to actually predict on this cycle: the top-N prioritized
        discovered markets. The rest are tracked in memory (score + reason) but
        NOT predicted on — the Sprint 5 "deep, not wide" behavior.

        Falls back to the legacy match_market listing only when discovery is
        empty (catalog outage); that path is not prioritized (it's a safety net).
        """
        if not self._discovered:
            self._discovery_pass()
        discovered = self._discovered.get(niche_name, [])
        if not discovered:
            return self._legacy_markets(niche_name, niche)

        # Pass the niche OBJECT so the prioritizer can ask it for data-coverage
        # (Addendum D — no niche-name branches live in the prioritizer).
        prioritized = self.prioritizer.prioritize(discovered, niche)
        max_n = cfg_get(self.config, "max_predictions_per_cycle",
                        {}).get(niche_name, 5)
        min_score = cfg_get(self.config, "priority_min_score", 0.25)

        top: list = []
        for pm in prioritized:
            predict = (len(top) < max_n and pm.score >= min_score
                       and self._predictable(pm.market))
            if predict:
                top.append(pm)
            # Track every market's priority; only predicted ones are followed.
            try:
                self.memory.record_priority(
                    pm.market.market_id, niche_name, pm.score, pm.rank,
                    pm.reasoning, predicted=predict)
            except Exception:  # noqa: BLE001 — tracking is best-effort
                log.exception("prioritize(%s): record_priority failed for %s",
                              niche_name, pm.market.market_id)
        self.reporter.prioritization_complete(niche_name, len(discovered), top)
        log.info("prioritize(%s): %d/%d markets prioritized this cycle",
                 niche_name, len(top), len(discovered))
        # Sprint 11 §C: mid-session rotation. High-scoring candidates NOT already
        # followed (and not in this cycle's top-N) may displace a lower-scoring
        # existing follow by a meaningful margin. The rotation object owns the
        # constraints (protected decisions, soon-closing, per-cycle cap).
        self._consider_rotations(niche_name, niche, prioritized, top)
        return [self._market_from_discovered(pm.market) for pm in top]

    def _consider_rotations(self, niche_name: str, niche, prioritized: list,
                            top: list) -> None:
        """Offer each high-scoring un-followed candidate to the rotation engine,
        emitting an embed when a displacement occurs. Best-effort and decoupled
        from the prediction path — a rotation failure never affects the scan."""
        if not cfg_get(self.config, "rotation_enabled", True):
            return
        min_score = cfg_get(self.config, "priority_min_score", 0.25)
        top_ids = {pm.market.market_id for pm in top}
        for pm in prioritized:
            if pm.score <= min_score or pm.market.market_id in top_ids:
                continue
            candidate = ScoredMarket.from_prioritized(pm, niche)
            try:
                result = self.rotation.consider_displacement(niche_name,
                                                             candidate)
            except Exception:  # noqa: BLE001 — rotation must not break the scan
                log.exception("rotation: consider_displacement failed for %s",
                              candidate.market_id)
                continue
            if result:
                log.info("rotation(%s): %s", niche_name, result.get("rationale"))
                try:
                    self.reporter.portfolio_rotation(niche_name, result)
                except Exception:  # noqa: BLE001 — reporting must not break scan
                    log.exception("rotation: portfolio_rotation emit failed")

    def _predictable(self, dm) -> bool:
        """Skip only markets we genuinely can't research yet: closing too soon.

        Sprint 6: a no-orderbook market is still worth a prediction (and is
        tracked early); the edge engine handles "don't bet without quotes"
        downstream. ``skip_markets_without_quotes`` (default False) can re-enable
        the old hard skip if ever wanted."""
        if (cfg_get(self.config, "skip_markets_without_quotes", False)
                and getattr(dm, "mid", None) is None):
            return False
        skip_hours = cfg_get(self.config, "skip_markets_closing_within_hours", 2)
        hours = _hours_to_close(getattr(dm, "closes_at", ""), time.time())
        if hours is not None and hours < skip_hours:
            return False
        return True

    def _legacy_markets(self, niche_name: str, niche) -> list[Market]:
        if cfg_get(self.config, "discovery_fallback_to_match", True):
            try:
                return [m for m in self.venue.get_markets()
                        if niche.match_market(m)]
            except Exception:  # noqa: BLE001
                log.exception("scan(%s): legacy market listing fallback failed",
                              niche_name)
        return []

    def _market_from_memory_row(self, row: dict) -> Market:
        """Reconstruct a Market from a stored discovered_markets row (used when
        re-predicting followed markets on restart)."""
        return Market(
            market_id=row.get("market_id", ""),
            venue=self.venue.name,
            title=row.get("title", ""),
            niche_hint=row.get("category", ""),
            close_time=_parse_close(row.get("closes_at", "")),
            raw={"discovered": True, "metadata": row.get("metadata", {}),
                 "series_ticker": row.get("series_ticker", ""),
                 "event_ticker": row.get("event_ticker", "")},
        )

    def _remember_prediction(self, niche_name: str, market: Market,
                             prediction, decision) -> None:
        """Mirror a prediction into market memory (only for discovery-claimed
        markets, so memory stays aligned with the discovered universe)."""
        if not self.memory.is_known(market.market_id):
            return
        fm = (getattr(decision, "detail", {}) or {}).get("fee_math") or {}
        chosen = fm.get("chosen") or {}
        self.memory.record_prediction(market.market_id, niche_name, {
            "model_prob": prediction.quant_prob,
            "ai_adjusted_prob": prediction.final_prob,
            "implied_prob": market.mid,
            "net_edge": chosen.get("net_edge"),
            "decision": "BET" if decision.accepted else "PASS",
            "pass_reason": None if decision.accepted else decision.reject_reason,
        })

    # ------------------------------------------------ pause / resume (S5)
    # Known registered data sources, in priority order, that an AI wishlist item
    # might be asking for. We map the freeform "what" onto one of these so a
    # restart can check whether it's now configured.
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

    def _bootstrap_chess(self) -> None:
        """First-run, one-time: build the titled-player handle crosswalk and
        backfill Titled Tuesday history, then re-evaluate followed chess markets
        so placeholder ratings get replaced with real ones. Idempotent via the
        capability ledger — never runs twice. Best-effort: a failure here must
        not block the trading loop."""
        niche = self.niches.get("chess")
        if niche is None:
            return
        if (cfg_get(self.config, "chess_bootstrap_on_startup", True)
                and not self.memory.has_capability("chess_player_resolver",
                                                   "chess")
                and self.memory.player_handle_count() == 0):
            log.info("chess: bootstrapping titled-player handle table "
                     "(one-time, ~5 minutes)...")
            try:
                niche.bootstrap_player_handles()
                self.mark_capability_added("chess_player_resolver", "chess")
            except Exception:  # noqa: BLE001
                log.exception("chess: player-handle bootstrap failed")
        if (cfg_get(self.config, "chess_tt_backfill_on_startup", True)
                and not self.memory.has_capability("chess_titled_tuesday",
                                                   "chess")):
            try:
                weeks = cfg_get(self.config, "chess_tt_backfill_weeks", 52)
                if niche.backfill_titled_tuesday(weeks=weeks):
                    self.mark_capability_added("chess_titled_tuesday", "chess")
            except Exception:  # noqa: BLE001
                log.exception("chess: titled-tuesday backfill failed")

    # ------------------------------------------------ background bootstraps
    def _start_background_bootstraps(self) -> None:
        """Launch every niche's ``bootstrap_*`` methods in daemon threads so the
        scan loop starts immediately. Bootstraps run continuously in the
        background until the niche reports each capability complete.

        Auto-resume behavior: bootstraps are called on EVERY startup. Each
        bootstrap function is responsible for checking what's already cached and
        only fetching what's missing. So if the bot is killed mid-bootstrap, the
        next startup picks up where it left off — no work is lost, no work is
        repeated. Replaces the old synchronous ``_bootstrap_chess`` call that
        blocked the scheduler for hours behind ~8,000 Chess.com calls.
        """
        import threading

        self._bootstrap_threads = []
        for niche in self.niches.values():
            bootstraps = [
                (name, getattr(niche, name))
                for name in dir(niche)
                if name.startswith("bootstrap_")
                and callable(getattr(niche, name))
            ]
            for name, fn in bootstraps:
                log.info(
                    "%s: launching background bootstrap '%s' "
                    "(non-blocking; resumes from cached state)",
                    niche.name, name,
                )
                t = threading.Thread(
                    target=self._run_bootstrap_safely,
                    args=(niche.name, name, fn),
                    name=f"bootstrap-{niche.name}-{name}",
                    daemon=True,
                )
                t.start()
                self._bootstrap_threads.append(t)

    def _run_bootstrap_safely(self, niche_name: str, fn_name: str, fn) -> None:
        """Run a bootstrap callable in a thread. Surface failures cleanly rather
        than killing the daemon thread silently. The bootstrap itself owns its
        progress logging and (via the returned status) completion signaling; the
        orchestrator brings the capability online when it first completes."""
        try:
            log.info("%s: bootstrap '%s' starting (background thread)",
                     niche_name, fn_name)
            result = fn()
            log.info("%s: bootstrap '%s' returned (result=%s)",
                     niche_name, fn_name, result)
            self._on_bootstrap_complete(niche_name, result)
        except Exception:  # noqa: BLE001 — a dead bootstrap ≠ a dead bot
            log.exception(
                "%s: bootstrap '%s' raised — bot continues without this "
                "capability; next startup will retry from cached state",
                niche_name, fn_name,
            )

    def _on_bootstrap_complete(self, niche_name: str, result) -> None:
        """When a bootstrap reports it finished a capability THIS run, bring that
        capability online: announce it and re-predict the markets that were
        waiting on it (Sprint 7 §6). Routed through ``mark_capability_added`` and
        guarded by the capability ledger so the re-evaluation + system embed fire
        exactly once — when the bootstrap first completes — not on the
        already-complete startups that follow."""
        if not isinstance(result, dict) or result.get("status") != "complete":
            return
        cap = result.get("capability")
        if not cap or self.memory.has_capability(cap, niche_name):
            return
        try:
            self.mark_capability_added(cap, niche_name)
        except Exception:  # noqa: BLE001 — re-eval must not kill the thread
            log.exception("%s: bringing capability '%s' online failed",
                          niche_name, cap)

    def _repredict_followed(self, niche_name: str) -> None:
        """Re-run the prediction pipeline on every currently-followed market in
        a niche (used when a previously-missing data source becomes available)."""
        niche = self.niches.get(niche_name)
        if niche is None:
            return
        for row in self.memory.get_followed_markets(niche_name):
            if row.get("settled"):
                continue
            market = self._market_from_memory_row(row)
            try:
                prediction = self.quant.predict(niche, market)
                if prediction is None:
                    continue
                prediction = self.ai.orchestrate(prediction, market,
                                                 niche=niche, mode="researcher")
                self.ledger.record_prediction(prediction)
                balance = self.venue.get_balance()
                decision = self.edge.evaluate(
                    prediction, market, bankroll=balance.cash,
                    remaining_market_capacity=(
                        self.guardian.remaining_market_capacity(
                            market.market_id)))
                self.reporter.prediction_made(
                    niche_name, prediction, market, decision,
                    labels=self._outcome_labels(niche, market))
                self._remember_prediction(niche_name, market, prediction,
                                          decision)
            except Exception:  # noqa: BLE001 — one market must not stop the rest
                log.exception("re-predict failed for %s", market.market_id)

    def _emit_following_status(self) -> None:
        """Daily: what the bot is actively following + any pending data
        requests. Posted to the system channel."""
        followed = {name: self.memory.get_followed_markets(name)
                    for name in self.niches}
        pending = self.memory.get_pending_data_requests()
        try:
            self.reporter.following_status(followed, pending)
        except Exception:  # noqa: BLE001 — reporting must not break the loop
            log.exception("following_status emit failed")

    # ------------------------------------------------ decisions (Sprint 10 §A)
    def _commit_decisions(self) -> None:
        """For each followed market, snapshot a new decision if one is due. Pure
        wiring; the WHEN/WHAT logic lives in engine/decision_maker. The prediction
        view is assembled from the ledger (numbers + AI reasoning + evidence) and
        memory (web searches), since decisions run decoupled from the scan."""
        if self._paused:
            return
        self._set_phase("committing_decisions")
        for niche_name, niche in self.niches.items():
            for row in self.memory.get_followed_markets(niche_name):
                market_id = row.get("market_id")
                if not market_id or row.get("settled"):
                    continue
                prediction = self._decision_view(market_id)
                if prediction is None:
                    continue
                try:
                    if not self.decision_maker.should_make_decision(market_id,
                                                                    prediction):
                        continue
                    decision_id = self.decision_maker.commit_decision(
                        market=row, prediction=prediction)
                except Exception:  # noqa: BLE001 — one market ≠ stop the rest
                    log.exception("commit_decision failed for %s", market_id)
                    continue
                if decision_id:
                    log.info("decision committed: niche=%s market=%s id=%d "
                             "direction=%s p=%.3f", niche_name, market_id,
                             decision_id, prediction.get("direction")
                             or ("YES" if (prediction.get("probability") or 0)
                                 > 0.5 else "NO"),
                             prediction.get("probability") or 0.0)
        self._set_phase("idle")

    def _decision_view(self, market_id: str) -> dict | None:
        """The DecisionMaker's prediction view: the ledger's normalized latest
        prediction enriched with the recent web searches recorded for the
        market."""
        view = self.ledger.decision_view(market_id)
        if view is None:
            return None
        try:
            since = time.time() - cfg_get(
                self.config, "decision_interval_seconds", 21600)
            view["web_search_calls"] = self.memory.get_web_search_calls_for_market(
                market_id, since_epoch=since)
        except Exception:  # noqa: BLE001 — enrichment is best-effort
            view["web_search_calls"] = []
        return view

    def _settlement_pass(self) -> dict:
        """Poll Kalshi for resolved markets and run the full learning pipeline.
        Returns a summary dict (for the startup ritual audit record)."""
        self._set_phase("settling")
        try:
            n = self.settlement_poller.poll(
                self.memory, self.ledger, self.catalog, self.reporter,
                venue=self.venue,
                min_sample=cfg_get(self.config, "learning_min_sample_size", 5),
                min_confidence=cfg_get(self.config, "learning_min_confidence",
                                       0.65),
                niches=self.niches)
            return {"settled": n}
        except Exception as exc:  # noqa: BLE001
            log.exception("settlement pass failed")
            return {"error": str(exc)[:300]}
        finally:
            self._set_phase("idle")

    # -------------------------------------------------- live activity (S12)
    def _set_phase(self, phase: str, detail: dict = None) -> None:
        """Publish the orchestrator's current phase for the activity dashboard.
        A cheap update on a single-row table. Niche-agnostic: the phase label and
        any per-niche context arrive from the caller (this helper holds no niche
        knowledge). Best-effort — a publish failure never affects trading."""
        self._phase = phase
        self._phase_detail = detail or {}
        try:
            self.memory.update_orchestrator_phase(phase, self._phase_detail)
        except Exception:  # noqa: BLE001 — instrumentation is never load-bearing
            log.exception("orchestrator: phase publish failed (%s)", phase)

    def _heartbeat(self) -> None:
        """Re-publish the current phase to refresh its ``last_updated_at`` without
        changing the label or its 'in this phase since' stamp. Driven by the 10s
        dashboard-command poll so the liveness signal stays fresh during the idle
        gap between scans (when the single scheduler thread is free). A long scan
        keeps the phase fresh on its own via the per-market ``_set_phase`` calls.
        Best-effort, exactly like ``_set_phase``."""
        self._set_phase(self._phase, self._phase_detail)

    # ------------------------------------------------------------- scan
    def scan_niche(self, niche_name: str) -> dict:
        """One full pass over one niche. Returns a small stats dict."""
        self._set_phase("scanning", {"niche": niche_name})
        niche = self.niches[niche_name]
        stats = {"niche": niche_name, "markets": 0, "predictions": 0,
                 "intents": 0, "orders": 0, "rejections": {}}

        if self.guardian.kill_switch_active():
            log.warning("scan(%s): kill switch active — skipping", niche_name)
            self.ledger.record_guardian_event("scan_skipped_kill_switch",
                                              {"niche": niche_name})
            self.guardian.notify("kill_switch_active",
                                 {"niche": niche_name, "action": "scan skipped"})
            return stats

        markets = self._prioritized_markets(niche_name, niche)
        stats["markets"] = len(markets)

        for idx, market in enumerate(markets, 1):
            # Heartbeat the phase per market: a niche scan can run for minutes
            # (quant + AI + web search per market), and the single scheduler
            # thread is blocked here, so the 10s snapshot/heartbeat job can't
            # fire meanwhile. Re-publishing "scanning" each market keeps the
            # dashboard's liveness signal fresh through a long cycle. Generic
            # detail keys only (no niche knowledge in the phase blob).
            self._set_phase("scanning", {"niche": niche_name,
                                         "processing": market.market_id,
                                         "queued": len(markets) - idx})
            # Advance resting maker orders against a fresh book first.
            if isinstance(self.venue, PaperVenue):
                for fill in self.venue.tick(market.market_id):
                    self.ledger.record_fill(fill)
                    self.reporter.fill(niche_name, fill)

            try:
                prediction = self.quant.predict(niche, market)
            except Exception:  # noqa: BLE001 — surface, don't crash the loop
                log.exception(
                    "scan(%s): quant.predict raised for %s (title=%r)",
                    niche_name, market.market_id, (market.title or "")[:80],
                )
                stats["rejections"]["quant_exception"] = (
                    stats["rejections"].get("quant_exception", 0) + 1
                )
                continue
            if prediction is None:
                meta = (market.raw or {}).get("metadata")
                log.info(
                    "scan(%s): quant returned None for %s "
                    "(title=%r, mid=%s, yes_bid=%s, yes_ask=%s, "
                    "close_time=%s, metadata=%s) — quant abstained",
                    niche_name, market.market_id,
                    (market.title or "")[:80],
                    getattr(market, "mid", None),
                    getattr(market, "yes_bid", None),
                    getattr(market, "yes_ask", None),
                    getattr(market, "close_time", None),
                    meta,
                )
                # S4: quant abstained (e.g. an unresolved chess subject). Give
                # the AI a standalone (no-baseline) research pass rather than
                # silently dropping the market. When the AI also can't run
                # (disabled / budget / failure) it returns None and we skip.
                try:
                    prediction = self.ai.orchestrate_standalone(market,
                                                                niche=niche)
                except Exception:  # noqa: BLE001 — AI failure must not crash scan
                    log.exception(
                        "scan(%s): ai.orchestrate_standalone raised for %s",
                        niche_name, market.market_id)
                    prediction = None
                if prediction is None:
                    stats["rejections"]["quant_and_ai_abstained"] = (
                        stats["rejections"].get("quant_and_ai_abstained", 0) + 1
                    )
                    continue
                log.info("scan(%s): quant abstained for %s — AI standalone "
                         "produced p=%.3f", niche_name, market.market_id,
                         prediction.final_prob)
                used_standalone = True
            else:
                used_standalone = False
            # Top-N prioritized markets get the full domain-expert researcher
            # pass (Sprint 5). This is a market we've chosen to go deep on.
            # AI failures fall through to quant-only — never drop the prediction.
            # (A standalone prediction already ran the AI; don't double-research.)
            try:
                if not used_standalone:
                    prediction = self.ai.orchestrate(
                        prediction, market, niche=niche, mode="researcher"
                    )
            except Exception:  # noqa: BLE001 — AI failure must not skip the market
                log.exception(
                    "scan(%s): ai.orchestrate raised for %s — proceeding with "
                    "quant-only prediction",
                    niche_name, market.market_id,
                )
                # Keep the original quant prediction; do not continue.
            self.ledger.record_prediction(prediction)
            stats["predictions"] += 1
            # We predicted on this market → we're actively following it.
            if self.memory.is_known(market.market_id):
                self.memory.mark_following(
                    market.market_id, niche_name, "predicted this cycle")

            adj = prediction.ai_adjustment
            if adj is not None and not adj.error:
                # Route the AI's data wishlist to the system channel (deduped
                # in the reporter). Each item explains what data would help and
                # how to get it. The reasoning itself rides the prediction embed.
                if adj.human_action_required:
                    wishlist = list(getattr(adj, "data_wishlist", ()) or ())
                    if wishlist:
                        for item in wishlist:
                            self.reporter.data_wishlist(
                                niche_name, item, market_id=market.market_id,
                                prediction_time=prediction.created_at)
                            # Persist as a pending request so a restart re-checks
                            # whether the source has since become available.
                            if item.get("human_action_required", True):
                                self._record_pending_request(
                                    market.market_id, niche_name, item)
                    elif adj.human_action_description:
                        self.reporter.ai_human_action_required(
                            niche_name, market.market_id,
                            adj.human_action_description)

            balance = self.venue.get_balance()
            decision = self.edge.evaluate(
                prediction, market,
                bankroll=balance.cash,
                remaining_market_capacity=self.guardian.remaining_market_capacity(
                    market.market_id),
            )
            self.reporter.prediction_made(
                niche_name, prediction, market, decision,
                labels=self._outcome_labels(niche, market))
            self._remember_prediction(niche_name, market, prediction, decision)
            self._track_top_edge(stats, market, decision)
            if not decision.accepted:
                stats["rejections"][decision.reject_reason] = \
                    stats["rejections"].get(decision.reject_reason, 0) + 1
                continue

            intent = decision.intent
            stats["intents"] += 1
            verdict = self.guardian.approve(intent, prediction,
                                            venue_is_live=self.venue.is_live())
            self.ledger.record_intent(intent, verdict.approved, verdict.reason)
            if not verdict.approved:
                log.info(
                    "scan(%s): guardian rejected %s — reason=%s",
                    niche_name, market.market_id, verdict.reason,
                )
                stats["rejections"][f"guardian_{verdict.reason}"] = (
                    stats["rejections"].get(f"guardian_{verdict.reason}", 0) + 1
                )
                continue

            order = Order(
                market_id=intent.market_id,
                side=intent.side,
                order_type=intent.order_type,
                quantity=intent.contracts,
                limit_price=intent.limit_price,
                bet_intent_id=intent.intent_id,
            )
            try:
                order = self.venue.place_order(order)
            except Exception:  # noqa: BLE001 — venue failure must not stop the scan
                log.exception("scan(%s): place_order failed on %s",
                              niche_name, intent.market_id)
                order.status = OrderStatus.REJECTED
            self.ledger.record_order(order)
            if order.status not in (OrderStatus.REJECTED, OrderStatus.PENDING):
                stats["orders"] += 1
                self.reporter.bet_placed(niche_name, intent, order, prediction)
            for fill in self.venue.get_fills(since=order.created_at):
                if fill.order_id == order.order_id:
                    self.ledger.record_fill(fill)

        try:
            stats["balance"] = self.venue.get_balance().cash
        except Exception:  # noqa: BLE001 — summary stats are best-effort
            stats["balance"] = 0.0
        stats["niche_exposure"] = self.ledger.open_exposure(niche=niche_name)
        self._last_scan_at[niche_name] = time.time()
        # Per-scan card is noise (fires every scan); opt-in only. The hourly
        # rollup is the default visibility surface for scan activity.
        if cfg_get(self.config, "report_per_scan_summary", False):
            self.reporter.niche_scan_complete(niche_name, stats)
        self._rollup_acc.setdefault(niche_name, []).append(stats)
        log.info("scan(%s): %s", niche_name, stats)
        return stats

    @staticmethod
    def _track_top_edge(stats: dict, market, decision) -> None:
        """Remember the highest-net-edge market seen this scan (for the rollup)."""
        fm = (getattr(decision, "detail", {}) or {}).get("fee_math") or {}
        chosen = fm.get("chosen") or {}
        net = chosen.get("net_edge")
        if net is None:
            return
        best = stats.get("top_edge")
        if best is None or net > best["net_edge"]:
            stats["top_edge"] = {"title": market.title, "net_edge": net,
                                 "market_id": market.market_id}

    def _maybe_emit_daily_summary(self) -> None:
        """Once per day at midnight CT: emit one summary embed of what the bot
        did, then reset the accumulator. Checked frequently by the scheduler; a
        CT-date rollover (relative to the last summary) is the trigger. Uses
        ``core/timefmt`` for the Central-time date so the boundary tracks
        CST/CDT automatically."""
        from core.timefmt import now_utc, to_central
        today = to_central(now_utc()).date().isoformat()
        if self._last_daily_summary_date is None:
            # Establish the baseline; first summary fires at the next rollover.
            self._last_daily_summary_date = today
            return
        if today == self._last_daily_summary_date:
            return
        self._last_daily_summary_date = today
        try:
            self.reporter.emit_daily_summary(self._build_day_stats())
        except Exception:  # noqa: BLE001 — reporting must not break the loop
            log.exception("daily summary emit failed")
        self._rollup_acc.clear()

    def _build_day_stats(self) -> dict:
        """Aggregate the day's accumulated per-scan stats into the daily-summary
        payload: predictions/bets per niche, AI spend today, and each niche's
        recent calibration. ``suggestions`` is a hook for the Sprint 9
        suggestions queue (empty until it lands)."""
        predictions: dict[str, int] = {}
        bets: dict[str, int] = {}
        for niche_name, scans in self._rollup_acc.items():
            predictions[niche_name] = sum(s.get("predictions", 0) for s in scans)
            bets[niche_name] = sum(s.get("orders", 0) for s in scans)
        calibration: dict[str, dict] = {}
        for niche_name in self.niches:
            try:
                calibration[niche_name] = self.memory.get_recent_calibration(
                    niche_name)
            except Exception:  # noqa: BLE001 — best-effort enrichment
                log.exception("daily summary: calibration read failed for %s",
                              niche_name)
        try:
            ai_cost = self.llm_budget.status().get("cost_today_usd", 0.0)
        except Exception:  # noqa: BLE001
            ai_cost = 0.0
        # Sprint 9: surface the top open suggestions (highest severity first) in
        # the daily digest so the operator sees what the auditor is flagging.
        suggestions: list[str] = []
        try:
            for s in self.memory.get_open_suggestions(min_severity=3)[:3]:
                suggestions.append(
                    f"[S{s.get('severity')}] {s.get('title')}"
                    + (f" (×{s.get('times_resurfaced')})"
                       if s.get("times_resurfaced") else ""))
        except Exception:  # noqa: BLE001 — best-effort enrichment
            log.exception("daily summary: suggestions read failed")
        return {
            "predictions": predictions,
            "bets": bets,
            "calibration": calibration,
            "ai_cost_usd": ai_cost,
            "suggestions": suggestions,
        }

    def scan_all(self) -> None:
        # Sprint 8: a soft pause (dashboard command) skips scanning entirely but
        # leaves the scheduler — and the command poller — running, so a Resume
        # command can be picked up. Not a process kill; that stays terminal-only.
        if self._paused:
            log.info("scan_all: orchestrator paused — skipping scan cycle")
            return
        self._scan_count += 1
        # Reset the per-cycle LLM budget counter: one scan cycle = one batch of
        # the per-cycle safety net (discovery batches + a few AI predictions),
        # after which the cycle degrades to quant-only/keyword-only.
        self.llm_budget.start_cycle()
        # Reset the per-cycle portfolio-rotation budget (Sprint 11 §C).
        self.rotation.start_cycle()
        interval = max(1, cfg_get(self.config, "discovery_interval_scans", 6))
        # Discovery on the first scan and every N scans thereafter.
        if not self._discovered or (self._scan_count - 1) % interval == 0:
            self._discovery_pass()
        for name in self.niches:
            # A niche toggled off (persistent niche_status table, Sprint 13) or
            # disabled in-session is skipped: still tracked, never scanned, until
            # it's toggled back on. Disabled niches STILL settle existing
            # decisions — the settlement poller never consults this guard, so a
            # mid-season disable preserves the track record of followed markets.
            status = self.memory.get_niche_status(name)
            if (status and not status["enabled"]) or name in self._disabled_niches:
                log.debug("scan: skipping disabled niche %s", name)
                continue
            self.scan_niche(name)
        # Back to rest between cycles — the activity dashboard reads this as
        # "idle" with the interval so it can show "next scan in Xm".
        self._set_phase("idle", {"interval_seconds": cfg_get(
            self.config, "scan_interval_seconds", 300)})

    # -------------------------------------------------- dashboard commands (S8)
    def _poll_dashboard_commands(self) -> None:
        """Apply pending dashboard commands. Runs every 10s (wiring only).

        Each command is fetched, dispatched to its handler, and marked
        applied/rejected/failed — a single command's failure can never crash the
        loop or affect the others. Afterward a small liveness snapshot is written
        for the dashboard's home hero (last pulse, bankroll, mode, guardian,
        budget, paused state)."""
        from core.dashboard_commands import (DashboardCommandError,
                                             apply_dashboard_command)
        try:
            pending = self.memory.get_pending_dashboard_commands()
        except Exception:  # noqa: BLE001 — a DB hiccup must not kill the loop
            log.exception("dashboard: failed to read pending commands")
            pending = []
        for cmd in pending:
            cmd_id = cmd.get("id")
            ctype = cmd.get("command_type", "")
            try:
                msg = apply_dashboard_command(self, ctype, cmd.get("params", {}))
                self.memory.mark_dashboard_command(cmd_id, "applied", msg)
                log.info("dashboard command %s applied: %s", ctype, msg)
            except DashboardCommandError as exc:
                log.warning("dashboard command %s rejected: %s", ctype, exc)
                self.memory.mark_dashboard_command(cmd_id, "rejected", str(exc))
            except Exception as exc:  # noqa: BLE001 — one bad command ≠ stop
                log.exception("dashboard command %s failed", ctype)
                self.memory.mark_dashboard_command(cmd_id, "failed", str(exc))
        self._write_dashboard_snapshot()
        # Liveness heartbeat: refresh the current phase's last_updated_at so the
        # /activity "Now" widget doesn't flip to "stale" during the idle gap
        # between scans (the gap can exceed the 180s staleness threshold). Cheap
        # single-row touch; runs on the same free-thread 10s cadence as the
        # snapshot above. During a scan the thread is busy and the per-market
        # _set_phase calls cover liveness instead.
        self._heartbeat()

    def _write_dashboard_snapshot(self) -> None:
        """Persist the orchestrator's live runtime state the dashboard can't
        recompute from the databases alone (paper cash, mode/venue, guardian
        status, LLM budget, pause/disabled state) plus a heartbeat timestamp.
        Best-effort: a snapshot failure must never affect trading."""
        try:
            payload = self._pulse_payload()
            payload["paused"] = self._paused
            payload["disabled_niches"] = sorted(self._disabled_niches)
            payload["llm_budget"] = self.llm_budget.status()
            # Sprint 9: surface the audit cadence + the auditor's own budget so
            # the /improvements page can show a "next audit in Xm" countdown.
            payload["audit_interval_seconds"] = cfg_get(
                self.config, "audit_interval_seconds", 3600)
            payload["audit_budget"] = self.audit_budget.status()
            payload["pulse_at"] = time.time()
            self.memory.set_system_state("dashboard_pulse", payload)
        except Exception:  # noqa: BLE001 — liveness snapshot is best-effort
            log.exception("dashboard: snapshot write failed")

    def _write_liveness_pulse(self) -> None:
        """Process-liveness signal for the dashboard hero. Written by a dedicated
        daemon thread (``LivenessHeartbeat``) on a fixed cadence, independent of
        the single scheduler thread — so a long startup ritual or scan can't
        freeze the 'bot is alive' dot. Deliberately tiny: ONLY a timestamp + pid,
        never phase or runtime state (those stay on the work thread so a real
        hang is still visible as a stale phase). Best-effort."""
        try:
            self.memory.set_system_state(
                "liveness_pulse", {"pulse_at": time.time(), "pid": os.getpid()})
        except Exception:  # noqa: BLE001 — liveness is never load-bearing
            log.exception("dashboard: liveness pulse write failed")

    def _repredict_market(self, market_id: str) -> None:
        """Re-run the full prediction pipeline on a single known market (the
        dashboard's 'reevaluate this market' command). Mirrors one iteration of
        ``_repredict_followed``."""
        row = self.memory.get_market(market_id)
        if row is None or row.get("settled"):
            return
        niche_name = row.get("niche", "")
        niche = self.niches.get(niche_name)
        if niche is None:
            return
        market = self._market_from_memory_row(row)
        try:
            prediction = self.quant.predict(niche, market)
            if prediction is None:
                return
            prediction = self.ai.orchestrate(prediction, market, niche=niche,
                                             mode="researcher")
            self.ledger.record_prediction(prediction)
            balance = self.venue.get_balance()
            decision = self.edge.evaluate(
                prediction, market, bankroll=balance.cash,
                remaining_market_capacity=(
                    self.guardian.remaining_market_capacity(market.market_id)))
            self.reporter.prediction_made(
                niche_name, prediction, market, decision,
                labels=self._outcome_labels(niche, market))
            self._remember_prediction(niche_name, market, prediction, decision)
        except Exception:  # noqa: BLE001 — one market must not stop the rest
            log.exception("re-predict failed for %s", market_id)

    @staticmethod
    def _outcome_labels(niche, market):
        """The niche's plain-language YES/NO labels for a market, or None.

        Best-effort: labeling is presentational and must never break the
        prediction or settlement path. The niche owns the semantics; the
        orchestrator only forwards the result to the reporter."""
        if niche is None:
            return None
        try:
            return niche.outcome_labels(market)
        except Exception:  # noqa: BLE001 — labels are cosmetic
            log.debug("outcome_labels failed", exc_info=True)
            return None

    # ----------------------------------------------------------- settle
    def settle_market(self, market_id: str, outcome_yes: bool) -> None:
        """Record a market resolution (manual via CLI for now; a settlement
        poller per venue is the natural next addition)."""
        self.ledger.record_outcome(market_id, self.venue.name, outcome_yes)
        if isinstance(self.venue, PaperVenue):
            pnl = self.venue.settle(market_id, outcome_yes)
            log.info("settled %s YES=%s paper pnl %+.2f",
                     market_id, outcome_yes, pnl)
        else:
            pnl = self.ledger.realized_pnl(market_id=market_id)
        last = self.ledger.latest_prediction(market_id) or {}
        niche_name = last.get("niche", "")
        # Feed market memory too, then extract learnings for the niche so a
        # manual settlement is as informative as an auto-polled one.
        if self.memory.is_known(market_id):
            self.memory.settle_market(market_id, outcome_yes)
            # Sprint 10 §A: resolve every committed decision on this market so a
            # manual settlement feeds the track record like an auto-polled one.
            try:
                self.memory.resolve_decisions(market_id, outcome_yes)
            except Exception:  # noqa: BLE001 — resolution must not break settle
                log.exception("settle: resolve_decisions failed for %s", market_id)
            if niche_name:
                try:
                    n = self.memory.extract_and_store_learnings(
                        niche_name,
                        min_sample=cfg_get(self.config,
                                           "learning_min_sample_size", 5),
                        min_confidence=cfg_get(self.config,
                                               "learning_min_confidence", 0.65))
                    for learning in self.memory.get_learnings(niche_name)[:n]:
                        self.reporter.learning_stored(niche_name, learning)
                except Exception:  # noqa: BLE001
                    log.exception("settle: learning extraction failed")
        labels = None
        niche = self.niches.get(niche_name)
        if niche is not None:
            row = self.memory.get_market(market_id) or {}
            meta = row.get("metadata") or {}
            try:
                labels = niche.outcome_labels_from_metadata(meta)
            except Exception:  # noqa: BLE001 — labels are cosmetic
                labels = None
        self.reporter.settlement(
            niche_name, market_id, outcome_yes,
            pnl=pnl, prediction_prob=last.get("final_prob", 0.5), labels=labels)

    # ------------------------------------------------------------- loop
    def run_forever(self) -> None:
        scheduler = Scheduler()
        interval = cfg_get(self.config, "scan_interval_seconds", 300)
        feedback_interval = cfg_get(self.config, "feedback_interval_seconds",
                                    24 * 3600)
        settle_interval = cfg_get(self.config,
                                  "settlement_poll_interval_seconds", 900)
        scheduler.every(interval, self.scan_all, name="scan_all")
        scheduler.every(settle_interval, self._settlement_pass,
                        name="settlement", run_immediately=False)
        # Sprint 10 §A: commit definitive decision snapshots every 6h (default).
        # Decoupled from the scan so a decision is a slow, deliberate crystallizing
        # of the rolling prediction — the unit the track record measures.
        scheduler.every(cfg_get(self.config, "decision_interval_seconds", 21600),
                        self._commit_decisions, name="decisions",
                        run_immediately=False)
        scheduler.every(feedback_interval, self._run_feedback,
                        name="feedback", run_immediately=False)
        # System pulse every 5 minutes — proves the bot is alive (the dashboard
        # now owns the live prediction view, so Discord is a sparse push channel).
        scheduler.every(300, self._pulse, name="pulse", run_immediately=False)
        # Daily activity digest at midnight CT (replaces the hourly rollup). The
        # check is cheap and frequent; it only emits on a CT-date rollover.
        scheduler.every(300, self._maybe_emit_daily_summary,
                        name="daily_summary", run_immediately=False)
        # Sprint 8: apply pending dashboard commands + refresh the liveness
        # snapshot every 10s. run_immediately writes a first snapshot at startup
        # so the dashboard shows live state before the first command/scan.
        scheduler.every(10, self._poll_dashboard_commands,
                        name="dashboard_commands", run_immediately=True)
        # Daily following-status digest (system channel).
        scheduler.every(24 * 3600, self._emit_following_status,
                        name="following_status", run_immediately=False)
        # Sprint 9: the self-improvement audit cycle, once per hour by default.
        # Read-only relative to the prediction pipeline; surfaces suggestions to
        # the dashboard's /improvements queue.
        scheduler.every(cfg_get(self.config, "audit_interval_seconds", 3600),
                        self._run_audit, name="audit", run_immediately=False)
        mode = "LIVE" if self.venue.is_live() else "PAPER"
        log.info("onus4 starting: venue=%s mode=%s niches=%s interval=%ss",
                 self.venue.name, mode, list(self.niches), interval)
        # Process-liveness heartbeat on its own daemon thread, started BEFORE the
        # (synchronous, pre-scheduler) startup ritual so a long ritual or scan
        # can't freeze the dashboard's 'bot alive' pulse. Decoupled from the work
        # thread by design — see core/heartbeat.py.
        liveness = LivenessHeartbeat(
            self._write_liveness_pulse,
            interval=cfg_get(self.config, "liveness_pulse_interval_seconds", 10))
        liveness.start()
        # Pause/resume: on startup, re-check whether any data source a followed
        # market was waiting on is now configured, and re-predict if so.
        try:
            self._recheck_pending_data()
        except Exception:  # noqa: BLE001 — startup recheck must not block the loop
            log.exception("startup pending-data recheck failed")
        # Sprint 11: the deliberate five-step wake-up sequence — capability
        # census, data-source health, portfolio reassessment, definitive
        # decisions, auditor priming — runs ONCE here, right before the main
        # loop. Recorded to startup_audits and surfaced on the dashboard. A
        # ritual failure is contained and must never block the scheduler.
        try:
            self.run_startup_ritual()
        except Exception:  # noqa: BLE001 — startup ritual must not block the loop
            log.exception("startup ritual failed")
        self.reporter.pulse(self._pulse_payload())
        # Sprint 7 §5/§6 + Sprint 8 fix: build the data sources the bot keeps
        # asking for (titled-player crosswalk, Titled Tuesday history) in
        # background daemon threads, NOT synchronously. The old synchronous
        # _bootstrap_chess() blocked the scheduler for hours behind ~8,000
        # Chess.com calls; this launches the bootstraps and returns immediately
        # so scanning starts now. Each bootstrap resumes from cached state and
        # runs to completion across restarts. Launched here (right before the
        # scheduler), never in __init__, so a half-built orchestrator can't
        # orphan threads.
        self._start_background_bootstraps()
        try:
            scheduler.start(block=True)
        except KeyboardInterrupt:
            log.info("KeyboardInterrupt — shutting down cleanly")
        finally:
            # Stop the scheduler first so no new work enters the queue.
            try:
                scheduler.stop()
            except Exception:  # noqa: BLE001
                log.exception("scheduler.stop() failed")
            # Stop the liveness heartbeat thread (the dashboard pulse will then
            # correctly go stale once the process is actually down).
            try:
                liveness.stop()
            except Exception:  # noqa: BLE001
                log.exception("liveness.stop() failed")
            # Then drain and stop the Discord reporter's background threads so
            # zombie threads can't post messages hours after we think we exited.
            try:
                self.reporter.shutdown(timeout=10)
            except Exception:  # noqa: BLE001
                log.exception("reporter.shutdown() failed")
            log.info("onus4 shutdown complete")

    def _run_feedback(self) -> None:
        self.feedback.run(self.quant, self.niches)
        # Per-niche calibration report → niche Discord channel, with a
        # trend vs the previous report (the "is it improving?" signal).
        from store.calibration import build_report
        for name in self.niches:
            cal = build_report(self.ledger, niche=name)
            report = {
                "n": cal.n,
                "quant_brier": cal.quant_brier,
                "quant_log_loss": cal.quant_log_loss,
                "final_brier": cal.final_brier,
                "final_log_loss": cal.final_log_loss,
                "ai_adjusted_count": cal.ai_adjusted_count,
                "ai_helped_count": cal.ai_helped_count,
                "ai_hurt_count": cal.ai_hurt_count,
                "realized_pnl": cal.realized_pnl,
                **self.ledger.niche_performance(name),
            }
            prev = self._last_final_brier.get(name)
            if prev is not None and cal.final_brier is not None:
                if cal.final_brier < prev - 1e-6:
                    report["brier_trend"] = "improving"
                elif cal.final_brier > prev + 1e-6:
                    report["brier_trend"] = "worsening"
                else:
                    report["brier_trend"] = "flat"
            if cal.final_brier is not None:
                self._last_final_brier[name] = cal.final_brier
            self.reporter.calibration_update(name, report)

    def _pulse_payload(self) -> dict:
        balance = self.venue.get_balance()
        return {
            "venue": self.venue.name,
            "mode": "LIVE" if self.venue.is_live() else "PAPER",
            "cash": balance.cash,
            "exposure": self.ledger.open_exposure(),
            "guardian": self.guardian.status(),
            "niches": list(self.niches),
            "last_scans": dict(self._last_scan_at),
        }

    def _pulse(self) -> None:
        self.reporter.pulse(self._pulse_payload())

    # -------------------------------------------------- self-improvement (S9)
    def _run_audit(self) -> None:
        """Wiring: dispatch the hourly audit cycle. All logic lives in
        ``audit.auditor`` — the orchestrator only decides when to fire and logs
        the result. Never lets an audit failure touch the trading loop."""
        if self._paused:
            return
        if not cfg_get(self.config, "audit_enabled", True):
            return
        self._set_phase("auditing")
        try:
            result = self.auditor.run_audit_cycle(niches=list(self.niches.keys()))
            log.info("audit cycle: audited=%d new=%d resurfaced=%d obsoleted=%d "
                     "(skipped=%s empty=%s)",
                     result.audited, result.new_suggestions, result.resurfaced,
                     result.obsoleted, result.skipped, result.empty)
        except Exception:  # noqa: BLE001 — an audit failure must not crash the bot
            log.exception("audit cycle failed")
        finally:
            self._set_phase("idle")

    # ============================================ startup ritual (Sprint 11)
    # The deliberate, observable five-step wake-up sequence. The orchestrator is
    # the dependency-injection container: it hands the StartupRitual bound
    # closures for the four data-producing steps and the memory/decision-maker/
    # reporter it persists through. The ritual owns the control flow; each step
    # here is thin wiring over modules that already exist.
    def run_startup_ritual(self):
        """Build and run the startup ritual once, before the scheduler starts.
        Returns the StartupAuditRecord (or None when disabled)."""
        if not cfg_get(self.config, "startup_ritual_enabled", True):
            return None
        self._set_phase("startup_ritual", {"step": "running"})
        ritual = StartupRitual(
            memory=self.memory, decision_maker=self.decision_maker,
            niches=self.niches, config=self.config,
            census_fn=self._startup_capability_census,
            health_fn=self._startup_data_source_health,
            pool_fn=self._startup_portfolio_pool,
            predict_view_fn=self._startup_predict_view,
            audit_prime_fn=self._startup_audit_prime,
            settle_fn=self._settlement_pass,
            progress_fn=self._startup_progress,
            reporter=self.reporter, process_pid=os.getpid())
        # The ritual is a one-time burst that front-loads decisions across every
        # enabled niche before the first scan cycle. Give it the larger startup
        # per-cycle LLM allowance (the daily call/dollar caps still apply) so an
        # early niche can't exhaust the budget and starve the rest. The first
        # scan_all() restores the steady-state cycle cap via start_cycle().
        self.llm_budget.start_startup_cycle()
        try:
            return ritual.run()
        finally:
            self._set_phase("idle")

    def _startup_progress(self, detail: dict) -> None:
        """Republish the 'startup_ritual' phase with the ritual's live progress
        detail (current step, and decisions done/total during the long step-4
        decision burst). Refreshes the phase's ``last_updated_at`` as work
        advances so the activity page shows real progress and a healthy ritual
        never looks hung. Best-effort, exactly like ``_set_phase``."""
        self._set_phase("startup_ritual", detail or {})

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

    def _startup_portfolio_pool(self, niche_name: str) -> list:
        """Step 3 input: a freshly discovered + prioritized score pool for the
        niche, as flat ScoredMarket views (the reassessment is purely score-
        based and never touches DiscoveredMarket internals)."""
        niche = self.niches.get(niche_name)
        if niche is None:
            return []
        # Re-run discovery so the pool reflects markets added since last run.
        try:
            self._discovery_pass()
        except Exception:  # noqa: BLE001 — fall back to whatever's cached
            log.exception("startup: discovery pass failed for %s", niche_name)
        discovered = self._discovered.get(niche_name, [])
        if not discovered:
            return []
        prioritized = self.prioritizer.prioritize(discovered, niche)
        return [ScoredMarket.from_prioritized(pm, niche) for pm in prioritized]

    def _startup_predict_view(self, row: dict, niche):
        """Step 4 worker: run a fresh predict + AI pass on a followed market and
        return the DecisionMaker's view of it (or None to skip)."""
        market_id = row.get("market_id")
        if not market_id:
            return None
        market = self._market_from_memory_row(row)
        try:
            prediction = self.quant.predict(niche, market)
            if prediction is None:
                prediction = self.ai.orchestrate_standalone(market, niche=niche)
            else:
                prediction = self.ai.orchestrate(prediction, market,
                                                 niche=niche, mode="researcher")
        except Exception:  # noqa: BLE001 — caught and reported by the ritual
            log.exception("startup: predict pipeline failed for %s", market_id)
            raise
        if prediction is None:
            return None
        try:
            self.ledger.record_prediction(prediction)
        except Exception:  # noqa: BLE001 — persistence best-effort
            log.exception("startup: record_prediction failed for %s", market_id)
        return self._decision_view(market_id)

    def _startup_audit_prime(self) -> dict:
        """Step 5: kick one immediate audit cycle in a daemon thread so the
        dashboard has fresh suggestions on session start. Non-blocking."""
        import threading

        def _run() -> None:
            try:
                result = self.auditor.run_audit_cycle(
                    niches=list(self.niches.keys()))
                log.info("startup audit: audited=%d new=%d",
                         getattr(result, "audited", 0),
                         getattr(result, "new_suggestions", 0))
            except Exception:  # noqa: BLE001 — a primed audit must not crash boot
                log.exception("startup audit failed")

        threading.Thread(target=_run, name="startup-audit", daemon=True).start()
        return {"status": "queued"}


def _parse_close(raw) -> float | None:
    """Kalshi close_time (ISO string) → unix epoch for relative-time display.
    Tolerant: returns None on anything unparseable rather than raising."""
    if not raw:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    import datetime
    try:
        return datetime.datetime.fromisoformat(
            str(raw).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None
