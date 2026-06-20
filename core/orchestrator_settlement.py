"""Settlement for the orchestrator (mixin).

Single responsibility: turning a market resolution into ledger outcomes, paper
P&L, resolved decisions, and extracted learnings — both the periodic poll
(``_settlement_pass``) and a manual/CLI settle (``settle_market``), plus the
niche's plain-language outcome labels for the settlement card.

A mixin, not a free-standing object: these methods keep operating on the same
``self`` (ledger, memory, venue, reporter, niches, settlement_poller) with
byte-identical behavior. The split is purely file-level cohesion. ``settle_market``
stays part of the orchestrator's public surface (the CLI calls it).
"""

from __future__ import annotations

import logging

from config import cfg_get
from venues.paper import PaperVenue

log = logging.getLogger(__name__)


class SettlementMixin:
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
        bet_type = None
        niche = self.niches.get(niche_name)
        if niche is not None:
            row = self.memory.get_market(market_id) or {}
            meta = row.get("metadata") or {}
            bet_type = meta.get("bet_type")
            try:
                labels = niche.outcome_labels_from_metadata(meta)
            except Exception:  # noqa: BLE001 — labels are cosmetic
                labels = None
        self.reporter.settlement(
            niche_name, market_id, outcome_yes,
            pnl=pnl, prediction_prob=last.get("final_prob", 0.5), labels=labels,
            bet_type=bet_type)
