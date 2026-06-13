"""Auto-settlement poller.

Markets settle on their own on Kalshi; the system shouldn't need a human at a
CLI to learn outcomes. This poller checks the markets we've predicted on
against Kalshi's live status and, when one finalizes, records the outcome
everywhere it matters: the ledger (for P&L/calibration), market memory (which
backfills prediction correctness), the paper venue (cash payout), a Discord
settlement embed, and a learning-extraction pass so the next scan is smarter.

Runs on its own cadence (``settlement_poll_interval_seconds``, default 15 min).
Idempotent: a market already settled in memory is skipped, so re-polling is
harmless.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


class SettlementPoller:
    """Polls for settled markets and records outcomes automatically."""

    # Kalshi statuses that mean "resolved, result is final".
    _FINAL_STATUSES = {"finalized", "settled"}

    def poll(self, memory, ledger, catalog, reporter, venue=None,
             min_sample: int = 5, min_confidence: float = 0.65) -> int:
        """Check unsettled predicted-on markets; record any that have resolved.

        ``catalog`` is a ``KalshiCatalogSource`` (used for per-market status —
        the parameter is named for the role, any object exposing
        ``get_market_status(ticker)`` works). ``venue`` is optional; when it's
        the paper venue, its cash is reconciled via ``settle()``.

        Returns the count of markets settled this poll.
        """
        settled_count = 0
        niches = self._niches_with_unsettled(memory)
        learned_niches: set[str] = set()

        for niche in niches:
            for market in memory.get_unsettled_markets(niche):
                ticker = market["market_id"]
                try:
                    status = catalog.get_market_status(ticker)
                except Exception as exc:  # noqa: BLE001 — one dead lookup ≠ stop
                    log.info("settlement: status lookup for %s failed: %s",
                             ticker, exc)
                    continue

                if (status.get("status", "").lower() not in self._FINAL_STATUSES
                        or status.get("outcome_yes") is None):
                    continue

                outcome_yes = bool(status["outcome_yes"])
                self._settle_one(market, niche, outcome_yes, memory, ledger,
                                 reporter, venue)
                settled_count += 1
                learned_niches.add(niche)

        # One learning-extraction pass per niche that just gained outcomes.
        for niche in learned_niches:
            try:
                n = memory.extract_and_store_learnings(
                    niche, min_sample=min_sample, min_confidence=min_confidence)
                if n:
                    log.info("settlement: extracted %d learnings for %s", n,
                             niche)
                    for learning in memory.get_learnings(niche)[:n]:
                        reporter.learning_stored(niche, learning)
            except Exception:  # noqa: BLE001
                log.exception("settlement: learning extraction failed for %s",
                              niche)

        if settled_count:
            log.info("settlement poll: settled %d markets", settled_count)
        return settled_count

    # ------------------------------------------------------------------
    def _settle_one(self, market: dict, niche: str, outcome_yes: bool,
                    memory, ledger, reporter, venue) -> None:
        ticker = market["market_id"]
        venue_name = getattr(venue, "name", "paper")
        ledger.record_outcome(ticker, venue_name, outcome_yes)
        memory.settle_market(ticker, outcome_yes)

        pnl = 0.0
        if venue is not None and hasattr(venue, "settle"):
            try:
                pnl = venue.settle(ticker, outcome_yes)
            except Exception:  # noqa: BLE001
                log.exception("settlement: venue settle failed for %s", ticker)
        if not pnl:
            pnl = ledger.realized_pnl(market_id=ticker)

        last = ledger.latest_prediction(ticker) or {}
        calibration = None
        if hasattr(memory, "get_recent_calibration"):
            try:
                calibration = memory.get_recent_calibration(niche, n=30)
            except Exception:  # noqa: BLE001 — enrichment is best-effort
                calibration = None
        reporter.settlement(
            last.get("niche", niche), ticker, outcome_yes,
            pnl=pnl, prediction_prob=last.get("final_prob", 0.5),
            title=market.get("title", ""), calibration=calibration)
        log.info("settlement: %s settled YES=%s pnl %+.2f", ticker,
                 outcome_yes, pnl)

    @staticmethod
    def _niches_with_unsettled(memory) -> list[str]:
        # Memory has no "list niches" call; derive from the unsettled rows of
        # the niches we know about by querying broadly. We read the distinct
        # niche set straight from the discovered_markets table.
        rows = memory._query(  # noqa: SLF001 — same package, intentional
            "SELECT DISTINCT niche FROM discovered_markets WHERE settled=0")
        return [r["niche"] for r in rows]
