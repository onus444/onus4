"""Main loop: scan → quant predict → AI orchestrate → edge → Guardian →
execute → ledger → (periodically) feedback.

The orchestrator owns wiring, not logic: every decision lives in the layer
responsible for it, which is what keeps new niches/sources/venues drop-in.
"""

from __future__ import annotations

import logging
import time

from config import cfg_get
from core.guardian import Guardian
from core.scheduler import Scheduler
from data_sources import register_source
from data_sources.chesscom import ChessComSource
from data_sources.esports_hltv import EsportsSource
from data_sources.lichess import LichessSource
from data_sources.odds.kalshi_odds import KalshiOddsSource
from data_sources.odds.polymarket_odds import PolymarketOddsSource
from edge.edge_engine import EdgeEngine
from engine.ai_orchestrator import AIOrchestrator
from engine.quant import QuantEngine
from niches.registry import build_niches
from reporting.discord_reporter import DiscordReporter
from store.feedback import FeedbackLoop
from store.ledger import Ledger
from venues.base import Order, OrderStatus, Venue
from venues.paper import PaperVenue

log = logging.getLogger(__name__)


class Orchestrator:
    def __init__(self, config, venue: Venue | None = None) -> None:
        self.config = config
        self.ledger = Ledger(cfg_get(config, "ledger_path", "onus4_ledger.sqlite"))

        # Data sources register globally so niches and the AI orchestrator
        # can resolve them by name.
        self.kalshi_odds = register_source(KalshiOddsSource(config))
        register_source(PolymarketOddsSource(config))
        register_source(LichessSource())
        register_source(ChessComSource())
        register_source(EsportsSource())

        self.niches = build_niches(config)
        self.quant = QuantEngine()
        self.ai = AIOrchestrator(config)
        self.edge = EdgeEngine(config)
        self.reporter = DiscordReporter(config)
        self.guardian = Guardian(config, self.ledger, reporter=self.reporter)
        self.feedback = FeedbackLoop(self.ledger, config)
        self._last_scan_at: dict[str, float] = {}
        self._last_final_brier: dict[str, float] = {}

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

    # ------------------------------------------------------------- scan
    def scan_niche(self, niche_name: str) -> dict:
        """One full pass over one niche. Returns a small stats dict."""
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

        try:
            markets = [m for m in self.venue.get_markets() if niche.match_market(m)]
        except Exception:  # noqa: BLE001
            log.exception("scan(%s): venue market listing failed", niche_name)
            return stats
        stats["markets"] = len(markets)

        for market in markets:
            # Advance resting maker orders against a fresh book first.
            if isinstance(self.venue, PaperVenue):
                for fill in self.venue.tick(market.market_id):
                    self.ledger.record_fill(fill)
                    self.reporter.fill(niche_name, fill)

            prediction = self.quant.predict(niche, market)
            if prediction is None:
                continue
            prediction = self.ai.orchestrate(prediction, market)
            self.ledger.record_prediction(prediction)
            stats["predictions"] += 1

            adj = prediction.ai_adjustment
            if adj is not None and not adj.error:
                if adj.human_action_required and adj.human_action_description:
                    self.reporter.ai_human_action_required(
                        niche_name, market.market_id,
                        adj.human_action_description)
                if abs(prediction.final_prob - prediction.quant_prob) > 1e-9:
                    self.reporter.ai_adjustment(niche_name, prediction, market)

            balance = self.venue.get_balance()
            decision = self.edge.evaluate(
                prediction, market,
                bankroll=balance.cash,
                remaining_market_capacity=self.guardian.remaining_market_capacity(
                    market.market_id),
            )
            self.reporter.prediction_made(niche_name, prediction, market,
                                          decision)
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
        self.reporter.niche_scan_complete(niche_name, stats)
        log.info("scan(%s): %s", niche_name, stats)
        return stats

    def scan_all(self) -> None:
        for name in self.niches:
            self.scan_niche(name)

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
        self.reporter.settlement(
            last.get("niche", ""), market_id, outcome_yes,
            pnl=pnl, prediction_prob=last.get("final_prob", 0.5))

    # ------------------------------------------------------------- loop
    def run_forever(self) -> None:
        scheduler = Scheduler()
        interval = cfg_get(self.config, "scan_interval_seconds", 300)
        feedback_interval = cfg_get(self.config, "feedback_interval_seconds",
                                    24 * 3600)
        scheduler.every(interval, self.scan_all, name="scan_all")
        scheduler.every(feedback_interval, self._run_feedback,
                        name="feedback", run_immediately=False)
        scheduler.every(3600, self._pulse, name="pulse", run_immediately=False)
        mode = "LIVE" if self.venue.is_live() else "PAPER"
        log.info("onus4 starting: venue=%s mode=%s niches=%s interval=%ss",
                 self.venue.name, mode, list(self.niches), interval)
        self.reporter.pulse(self._pulse_payload())
        try:
            scheduler.start(block=True)
        except KeyboardInterrupt:
            log.info("shutting down")
            scheduler.stop()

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
