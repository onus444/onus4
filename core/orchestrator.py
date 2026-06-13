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
        self.guardian = Guardian(config, self.ledger)
        self.feedback = FeedbackLoop(self.ledger, config)
        self.reporter = DiscordReporter(config)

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
                    self.reporter.fill(fill)

            prediction = self.quant.predict(niche, market)
            if prediction is None:
                continue
            prediction = self.ai.orchestrate(prediction, market)
            self.ledger.record_prediction(prediction)
            stats["predictions"] += 1

            balance = self.venue.get_balance()
            decision = self.edge.evaluate(
                prediction, market,
                bankroll=balance.cash,
                remaining_market_capacity=self.guardian.remaining_market_capacity(
                    market.market_id),
            )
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
                self.reporter.bet_placed(intent, order, prediction)
            for fill in self.venue.get_fills(since=order.created_at):
                if fill.order_id == order.order_id:
                    self.ledger.record_fill(fill)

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
        self.reporter.settlement(market_id, outcome_yes)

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

    def _pulse_payload(self) -> dict:
        balance = self.venue.get_balance()
        return {
            "venue": self.venue.name,
            "mode": "LIVE" if self.venue.is_live() else "PAPER",
            "cash": balance.cash,
            "exposure": self.ledger.open_exposure(),
            "guardian": self.guardian.status(),
        }

    def _pulse(self) -> None:
        self.reporter.pulse(self._pulse_payload())
