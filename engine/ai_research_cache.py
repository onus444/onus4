"""Research-cache seam for the AI orchestrator (mixin).

Single responsibility: the per-market and per-event (game) research cache — its
keys, and rebuilding/applying a cached ``AIAdjustment`` onto a fresh prediction
(including the game-sibling MIRROR, where one side of a mutually-exclusive event
inherits the complement of the other side's research). The cache is what lets the
expensive researcher run once per (market, quant-prob) and once per event, not
once per scan.

A mixin, not a free-standing object: the methods keep operating on the same
``self`` and are byte-identical to their previous in-class form. The split is
purely file-level cohesion; the orchestrator composes it via inheritance.
"""

from __future__ import annotations

import logging

from engine.prediction import AIAdjustment

log = logging.getLogger(__name__)


class ResearchCacheMixin:
    # ------------------------------------------------- research cache (§8)
    @staticmethod
    def _research_cache_key(prediction, market, niche):
        niche_name = getattr(niche, "name", None) or getattr(
            prediction, "niche", "")
        mid = getattr(market, "market_id", None)
        if not mid:
            return None
        feat = (getattr(prediction, "confidence_components", {}) or {}).get(
            "feature_completeness", 0)
        return (niche_name, mid, prediction.model_name,
                round(prediction.quant_prob, 3), round(float(feat or 0), 2))

    @staticmethod
    def _coherence_cache_key(prediction, market, niche):
        """Cache key for the EVENT (game), shared by both complementary sides,
        or None. Folds in the quant prob so it invalidates exactly when fresh
        data would make re-research worthwhile — same discipline as the
        per-market key, but keyed by the niche's event-level coherence group."""
        if niche is None or not hasattr(niche, "coherence_group"):
            return None
        try:
            group = niche.coherence_group(market)
        except Exception:  # noqa: BLE001 — a bad key just disables the share
            return None
        if not group:
            return None
        niche_name = getattr(niche, "name", None) or getattr(
            prediction, "niche", "")
        return (niche_name, "GAME", group)

    def _apply_mirrored(self, prediction, cached: dict):
        """Apply a game-sibling's research to THIS side as the complement. The
        two sides of an event are mutually exclusive, so this side's YES prob is
        ``1 - sibling_prob``; the quant baselines are already complementary, so
        the mirrored applied prob respects this side's bounds. Reasoning text is
        game-level and carried over, tagged so the mirror is auditable."""
        def _complement(p):
            return max(1e-4, min(1 - 1e-4, 1.0 - float(p)))

        req = cached.get("requested_prob")
        applied = cached.get("applied_prob")
        mirror_req = None if req is None else _complement(req)
        mirror_applied = (prediction.quant_prob if applied is None
                          else _complement(applied))
        rationale = str(cached.get("rationale", ""))
        adj = AIAdjustment(
            requested_prob=mirror_req,
            applied_prob=mirror_applied,
            vetoed=bool(cached.get("vetoed", False)),
            rationale=("[mirrored from game sibling] " + rationale).strip(),
            confidence=float(cached.get("confidence", 0.5)),
            data_requests_made=0,
            model=str(cached.get("model", "")),
            clamped=bool(cached.get("clamped", False)),
            sources_queried=tuple(cached.get("sources_queried", ())),
            human_action_required=bool(cached.get("human_action_required",
                                                  False)),
            human_action_description=str(
                cached.get("human_action_description", "")),
            reasoning_human=str(cached.get("reasoning_human", "")),
            summary=str(cached.get("summary", "")),
            key_points=tuple(cached.get("key_points", ())),
            quant_flags=tuple(cached.get("quant_flags", ())),
            evidence_used=tuple(cached.get("evidence_used", ())),
            data_wishlist=tuple(cached.get("data_wishlist", ())),
        )
        prediction.ai_adjustment = adj
        prediction.final_prob = adj.applied_prob
        return prediction

    @staticmethod
    def _adjustment_to_dict(adj: AIAdjustment) -> dict:
        return {
            "requested_prob": adj.requested_prob,
            "applied_prob": adj.applied_prob,
            "vetoed": adj.vetoed,
            "rationale": adj.rationale,
            "confidence": adj.confidence,
            "data_requests_made": adj.data_requests_made,
            "model": adj.model,
            "clamped": adj.clamped,
            "sources_queried": list(adj.sources_queried),
            "human_action_required": adj.human_action_required,
            "human_action_description": adj.human_action_description,
            "reasoning_human": adj.reasoning_human,
            "summary": adj.summary,
            "key_points": list(adj.key_points),
            "quant_flags": list(adj.quant_flags),
            "evidence_used": list(adj.evidence_used),
            "data_wishlist": list(adj.data_wishlist),
        }

    def _apply_cached(self, prediction, cached: dict):
        """Rebuild an AIAdjustment from a cache hit and apply it. The cache key
        pins the quant prob, so the stored applied_prob is still valid."""
        adj = AIAdjustment(
            requested_prob=cached.get("requested_prob"),
            applied_prob=cached.get("applied_prob", prediction.quant_prob),
            vetoed=bool(cached.get("vetoed", False)),
            rationale=str(cached.get("rationale", "")),
            confidence=float(cached.get("confidence", 0.5)),
            data_requests_made=int(cached.get("data_requests_made", 0)),
            model=str(cached.get("model", "")),
            clamped=bool(cached.get("clamped", False)),
            sources_queried=tuple(cached.get("sources_queried", ())),
            human_action_required=bool(cached.get("human_action_required",
                                                  False)),
            human_action_description=str(
                cached.get("human_action_description", "")),
            reasoning_human=str(cached.get("reasoning_human", "")),
            summary=str(cached.get("summary", "")),
            key_points=tuple(cached.get("key_points", ())),
            quant_flags=tuple(cached.get("quant_flags", ())),
            evidence_used=tuple(cached.get("evidence_used", ())),
            data_wishlist=tuple(cached.get("data_wishlist", ())),
        )
        prediction.ai_adjustment = adj
        prediction.final_prob = adj.applied_prob
        return prediction
