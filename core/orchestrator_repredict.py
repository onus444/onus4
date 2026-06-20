"""Re-prediction for the orchestrator (mixin).

Single responsibility: re-running the full quant→AI→edge prediction pipeline on
markets that are already followed — either every followed market in a niche
(``_repredict_followed``, used when a missing data source/capability comes
online) or a single market on demand (``_repredict_market``, the dashboard's
"reevaluate this market" command).

A mixin, not a free-standing object: identical ``self`` (quant, ai, ledger,
venue, edge, guardian, reporter, memory, niches) and byte-identical behavior.
Both are one iteration of the same pipeline ``scan_niche`` runs, minus discovery
and order placement.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


class RepredictMixin:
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
