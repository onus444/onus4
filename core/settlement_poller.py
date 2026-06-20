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

import json
import logging

log = logging.getLogger(__name__)


class SettlementPoller:
    """Polls for settled markets and records outcomes automatically."""

    # Kalshi statuses that mean "resolved, result is final".
    _FINAL_STATUSES = {"finalized", "settled"}

    def poll(self, memory, ledger, catalog, reporter, venue=None,
             min_sample: int = 5, min_confidence: float = 0.65,
             niches=None) -> int:
        """Check unsettled predicted-on markets; record any that have resolved.

        ``catalog`` is a ``KalshiCatalogSource`` (used for per-market status —
        the parameter is named for the role, any object exposing
        ``get_market_status(ticker)`` works). ``venue`` is optional; when it's
        the paper venue, its cash is reconciled via ``settle()``. ``niches`` is
        an optional ``{name: Niche}`` map so settled outcomes can feed each
        QuantModel's ``update_from_outcome`` learning hook (Sprint 7 §4).

        Returns the count of markets settled this poll.
        """
        settled_count = 0
        niches_map = niches or {}
        niche_names = self._niches_with_unsettled(memory)
        learned_niches: set[str] = set()

        for niche in niche_names:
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
                                 reporter, venue, niches_map)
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
                    memory, ledger, reporter, venue, niches_map=None) -> None:
        ticker = market["market_id"]
        venue_name = getattr(venue, "name", "paper")
        ledger.record_outcome(ticker, venue_name, outcome_yes)
        memory.settle_market(ticker, outcome_yes)

        # Sprint 10 §A: fill in the resolution fields of EVERY decision the bot
        # ever made on this market — not just the latest. The whole history joins
        # the track record (a day-1-right, day-3-wrong sequence is itself signal).
        resolved_decisions = []
        if hasattr(memory, "resolve_decisions"):
            try:
                resolved_decisions = memory.resolve_decisions(ticker, outcome_yes)
            except Exception:  # noqa: BLE001 — resolution must not break settlement
                log.exception("settlement: resolve_decisions failed for %s",
                              ticker)

        pnl = 0.0
        if venue is not None and hasattr(venue, "settle"):
            try:
                pnl = venue.settle(ticker, outcome_yes)
            except Exception:  # noqa: BLE001
                log.exception("settlement: venue settle failed for %s", ticker)
        if not pnl:
            pnl = ledger.realized_pnl(market_id=ticker)

        last = ledger.latest_prediction(ticker) or {}
        # Sprint 7 §4: feed the active-learning loop — record the calibration
        # data point and fire the model's learning hook. Every settlement makes
        # the next prediction smarter (sample count grows, rolling Brier sharpens).
        self._record_active_learning(market, niche, outcome_yes, last, memory,
                                     niches_map or {})
        self._post_settlement_audit(market, niche, outcome_yes, last,
                                    niches_map or {})
        calibration = None
        if hasattr(memory, "get_recent_calibration"):
            try:
                calibration = memory.get_recent_calibration(niche, n=30)
            except Exception:  # noqa: BLE001 — enrichment is best-effort
                calibration = None
        # The bot's official call (the latest committed decision) rides the embed.
        bot_decision = max(resolved_decisions,
                           key=lambda d: d.get("decision_id", 0),
                           default=None)
        # Name the YES/NO sides for the embed so "Settled NO" reads as
        # "Colorado Rockies did not win". The niche owns the semantics.
        labels = None
        niche_obj = (niches_map or {}).get(niche)
        if niche_obj is not None:
            try:
                labels = niche_obj.outcome_labels_from_metadata(
                    market.get("metadata") or {})
            except Exception:  # noqa: BLE001 — labels are cosmetic
                labels = None
        reporter.settlement(
            last.get("niche", niche), ticker, outcome_yes,
            pnl=pnl, prediction_prob=last.get("final_prob", 0.5),
            title=market.get("title", ""), calibration=calibration,
            decision=bot_decision, labels=labels,
            bet_type=(market.get("metadata") or {}).get("bet_type"))
        log.info("settlement: %s settled YES=%s pnl %+.2f", ticker,
                 outcome_yes, pnl)

    def _post_settlement_audit(self, market: dict, niche: str,
                               outcome_yes: bool, last: dict,
                               niches_map: dict) -> None:
        """Fire the niche's post-settlement integrity hook (default no-op).
        Niche-agnostic; best-effort — never breaks settlement."""
        niche_obj = (niches_map or {}).get(niche)
        audit_fn = getattr(niche_obj, "post_settlement_audit", None)
        if not callable(audit_fn):
            return
        try:
            feats = json.loads(last.get("features_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            feats = {}
        try:
            audit_fn(market["market_id"], outcome_yes, feats)
        except Exception:  # noqa: BLE001 — settlement audit is best-effort
            log.exception("settlement: post_settlement_audit failed for %s",
                          market.get("market_id"))

    def _record_active_learning(self, market: dict, niche: str,
                                outcome_yes: bool, last: dict, memory,
                                niches_map: dict) -> None:
        """Store the per-model calibration point and fire ``update_from_outcome``.
        Best-effort: a learning failure must never break settlement."""
        meta = market.get("metadata") or {}
        model_name = last.get("model_name") or ""
        if not model_name:
            return
        feats = {}
        try:
            feats = json.loads(last.get("features_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            feats = {}
        market_type = (meta.get("market_type") or meta.get("match_type")
                       or feats.get("market_type") or "unknown")
        quant = last.get("quant_prob")
        final = last.get("final_prob")
        ai_adj = final if (final is not None and quant is not None
                           and abs(final - quant) > 1e-9) else None
        # Remember the calibration point under every canonical form of the
        # subject (the niche owns that mapping — e.g. MLB stores both 'CHC' and
        # 'Chicago Cubs') so this history cross-references the online per-team
        # ratings (which key on canonical names) instead of splitting the team
        # across two records. Falls back to the raw metadata subjects.
        niche_obj = (niches_map or {}).get(niche)
        subjects = []
        if niche_obj is not None and hasattr(niche_obj, "canonical_subjects"):
            try:
                subjects = list(niche_obj.canonical_subjects(meta))
            except Exception:  # noqa: BLE001 — best-effort enrichment
                subjects = []
        if not subjects:
            subjects = [s for s in (meta.get("player_a"), meta.get("player_b"),
                                    meta.get("team_a"), meta.get("team_b")) if s]
        try:
            memory.record_outcome_for_calibration(
                market_id=market["market_id"], niche=niche,
                model_name=model_name, market_type=market_type,
                predicted_prob=quant, ai_adjusted_prob=ai_adj,
                outcome_yes=outcome_yes, subjects=subjects)
        except Exception:  # noqa: BLE001
            log.exception("settlement: calibration record failed for %s",
                          market["market_id"])

        # Fire the model's learning hook (default no-op for most models).
        niche_obj = niches_map.get(niche)
        if niche_obj is None:
            return
        model = (getattr(niche_obj, "models", {}) or {}).get(market_type)
        if model is None:
            return
        try:
            context = (niche_obj._build_context()
                       if hasattr(niche_obj, "_build_context") else {})
            model.update_from_outcome(
                {**last, "metadata": meta, "features": feats},
                outcome_yes, context)
        except Exception:  # noqa: BLE001 — learning is best-effort
            log.exception("settlement: update_from_outcome failed for %s",
                          market["market_id"])

    @staticmethod
    def _niches_with_unsettled(memory) -> list[str]:
        # Memory has no "list niches" call; derive from the unsettled rows of
        # the niches we know about by querying broadly. We read the distinct
        # niche set straight from the discovered_markets table.
        rows = memory._query(  # noqa: SLF001 — same package, intentional
            "SELECT DISTINCT niche FROM discovered_markets WHERE settled=0")
        return [r["niche"] for r in rows]
