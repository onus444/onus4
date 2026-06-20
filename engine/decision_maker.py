"""Crystallizes a rolling prediction into a definitive, snapshot decision.

Single responsibility: given the latest prediction for a market and its historical
decision-snapshots (if any), decide whether to commit a new decision now, and if
so what direction and probability.

A *prediction* updates every scan; a *decision* is the bot's official, immutable,
point-in-time call — the unit of track-record analysis. This module owns only the
WHEN and the WHAT of a decision. It depends on nothing but ``config`` and the
``store`` memory handle it's given: no niches, no dashboard, no reporting. The
``prediction`` it receives is a plain view (dict or object) carrying the fields
below — the orchestrator assembles it from the ledger + memory (wiring).
"""

from __future__ import annotations

import logging
import time

from config import cfg_get

log = logging.getLogger(__name__)

# The hard "don't fake a call" floor. Below this confidence — or when the
# prediction explicitly declined — no decision is recorded at all.
_ABSTAIN_CONFIDENCE = 0.05


def _get(obj, key, default=None):
    """Read ``key`` from a dict or an object, tolerant of either shape."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


class DecisionMaker:
    """Decides when to snapshot a rolling prediction into a committed decision."""

    def __init__(self, memory, config) -> None:
        self.memory = memory
        self.config = config

    # ------------------------------------------------------------------
    def should_make_decision(self, market_id: str, latest_prediction) -> bool:
        """Return True if a new decision should be snapshotted for this market.

        Trigger criteria (any of):
        - No prior decision exists yet AND confidence >= decision_min_confidence.
        - The last decision is older than decision_refresh_hours AND the latest
          probability differs from it by >= decision_refresh_delta.
        - Feature completeness jumped >= decision_refresh_feature_jump since the
          last decision (new signal arrived, e.g. an MLB game's starters posted).
        - The AI cites new evidence not present in the prior decision's evidence.

        Never triggers when we'd only abstain (decline_reason set, or confidence
        below the abstain floor) — there's nothing to commit."""
        confidence = float(_get(latest_prediction, "confidence", 0.0) or 0.0)
        decline = _get(latest_prediction, "decline_reason", "")
        if decline or confidence < _ABSTAIN_CONFIDENCE:
            return False

        last = self.memory.get_latest_decision(market_id)
        if last is None:
            min_conf = cfg_get(self.config, "decision_min_confidence", 0.05)
            return confidence >= min_conf

        probability = float(_get(latest_prediction, "probability", 0.5) or 0.5)
        refresh_delta = cfg_get(self.config, "decision_refresh_delta", 0.05)
        age_h = _age_hours(last.get("decided_at"))

        # Sprint 11 §D: the first scheduled refresh AFTER a startup-committed
        # decision comes sooner than the steady-state cadence, so a fresh session
        # confirms its startup call promptly (4h vs 24h). A startup decision is a
        # snapshot of the bot's best guess at boot; one early confirm is healthy.
        if str(last.get("origin") or "") == "startup_ritual":
            post_startup_hours = cfg_get(
                self.config, "decision_refresh_initial_post_startup_hours", 4)
            if age_h is not None and age_h >= post_startup_hours:
                return True

        # Steady state: re-snapshot at most every ``refresh_hours`` and only when
        # the probability has actually moved by >= the refresh delta.
        refresh_hours = cfg_get(
            self.config, "decision_refresh_steady_state_hours",
            cfg_get(self.config, "decision_refresh_hours", 24))
        if (age_h is not None and age_h >= refresh_hours
                and abs(probability - float(last.get("probability", 0.5)))
                >= refresh_delta):
            return True

        # Newly-arrived signal: a material jump in feature completeness means the
        # quant now sees inputs it lacked before (e.g. an MLB game's starters,
        # weather, or park posted as game time approaches). Refresh promptly even
        # inside the steady-state window — a far-out follow that was shrunk toward
        # 0.5 for missing pitchers should commit its better-informed call as soon
        # as the data lands, not wait out the full cadence. Niche-agnostic: any
        # model that reports feature_completeness benefits.
        feat_now = (_get(latest_prediction, "confidence_components", {})
                    or {}).get("feature_completeness")
        feat_prior = (last.get("confidence_components") or {}).get(
            "feature_completeness")
        if (feat_now is not None and feat_prior is not None):
            jump = cfg_get(self.config, "decision_refresh_feature_jump", 0.20)
            if float(feat_now) - float(feat_prior) >= jump:
                return True

        # The auditor surfaced a high-severity suggestion touching this market in
        # the last hour — new context worth a fresh snapshot (Sprint 11 §D).
        if self._auditor_flagged_recently(market_id):
            return True

        # Materially changed reasoning: the AI cites evidence the last decision
        # didn't have. A genuinely new fact is worth a fresh snapshot.
        new_evidence = {str(e).strip().lower()
                        for e in (_get(latest_prediction, "evidence_used", []) or [])
                        if e}
        prior_evidence = {str(e).strip().lower()
                          for e in (last.get("evidence_used") or []) if e}
        if new_evidence - prior_evidence:
            return True
        return False

    def _auditor_flagged_recently(self, market_id: str) -> bool:
        """True when an open high-severity auditor suggestion cited this market
        within the last hour. Best-effort — a store without the suggestions table
        (older DB) simply never triggers this path."""
        fn = getattr(self.memory, "recent_high_severity_suggestion_market_ids",
                     None)
        if not callable(fn):
            return False
        try:
            return market_id in fn(hours=1.0, min_severity=4)
        except Exception:  # noqa: BLE001 — refresh signal is best-effort
            return False

    def commit_decision(self, market, prediction, origin: str = "scheduled"):
        """Snapshot the current state into market_decisions. Returns the
        decision_id, or None when we abstain (confidence below the floor, or a
        declined prediction) — we never fake a call with nothing behind it.

        ``origin`` records what triggered the snapshot (Sprint 11): the scheduled
        6-hourly committer passes the default 'scheduled'; the startup ritual
        passes 'startup_ritual'. The snapshot is immutable: never updated, only
        superseded by a future decision on the same market."""
        confidence = float(_get(prediction, "confidence", 0.0) or 0.0)
        decline = _get(prediction, "decline_reason", "")
        if decline or confidence < _ABSTAIN_CONFIDENCE:
            log.info("decision_maker: abstaining on %s (conf=%.3f decline=%r)",
                     _get(prediction, "market_id", "?"), confidence, decline)
            return None

        probability = float(_get(prediction, "probability", 0.5) or 0.5)
        direction = "YES" if probability > 0.5 else "NO"
        return self.memory.record_decision(
            market_id=_get(prediction, "market_id", "")
            or _get(market, "market_id", ""),
            niche=_get(prediction, "niche", "") or _get(market, "niche", ""),
            direction=direction,
            probability=probability,
            confidence=confidence,
            confidence_components=_get(prediction, "confidence_components", {}),
            quant_prob=_get(prediction, "quant_prob"),
            quant_model=_get(prediction, "quant_model"),
            ai_adjusted_prob=_get(prediction, "ai_adjusted_prob"),
            ai_confidence=_get(prediction, "ai_confidence"),
            ai_reasoning=_get(prediction, "ai_reasoning"),
            summary=_get(prediction, "summary"),
            key_points=_get(prediction, "key_points", []),
            quant_flags=_get(prediction, "quant_flags", []),
            evidence_used=_get(prediction, "evidence_used", []),
            web_search_calls=_get(prediction, "web_search_calls", []),
            data_wishlist=_get(prediction, "data_wishlist", []),
            market_state=self._market_state(market, prediction),
            origin=origin,
            data_sources_consulted=_get(prediction, "data_sources_consulted", []),
        )

    @staticmethod
    def _market_state(market, prediction) -> dict:
        """The yes_bid/yes_ask/volume snapshot at decision time, from whatever the
        market view exposes (a venue Market carries bid/ask; a stored row carries
        volume; the prediction view carries the implied prob)."""
        state: dict = {}
        for key in ("yes_bid", "yes_ask", "volume", "mid"):
            v = _get(market, key)
            if v is not None:
                state[key] = v
        implied = _get(prediction, "implied_prob")
        if implied is not None:
            state["implied_prob"] = implied
        return state


def _age_hours(decided_at) -> float | None:
    """Hours since an ISO ``%Y-%m-%dT%H:%M:%SZ`` decision timestamp, or None."""
    if not decided_at:
        return None
    try:
        epoch = time.mktime(time.strptime(str(decided_at), "%Y-%m-%dT%H:%M:%SZ"))
        epoch -= time.timezone  # strptime/mktime treat the struct as local
    except (ValueError, TypeError):
        return None
    return max(0.0, (time.time() - epoch) / 3600.0)
