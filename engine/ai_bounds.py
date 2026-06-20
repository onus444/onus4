"""Adjustment-bounds seam for the AI orchestrator (mixin).

Single responsibility: turning the model's raw decision dict into a bounded,
recorded ``AIAdjustment`` — clamping the requested probability to within
``ai_max_abs_adjustment`` of the quant spine (or accepting a full-range estimate
in standalone mode), honoring veto, truncating the human-facing fields, and
normalizing the data wishlist. This is where Design Truth 3a ("the LLM is not a
probability oracle") is enforced IN CODE, regardless of what the model returns.

A mixin, not a free-standing object: byte-identical to the previous in-class
methods, operating on the same ``self`` (config). Split out for cohesion; the
orchestrator composes it via inheritance.
"""

from __future__ import annotations

import logging

from config import cfg_get
from engine.prediction import AIAdjustment, Prediction

log = logging.getLogger(__name__)


class BoundsMixin:
    def _apply_bounds(self, decision: dict, prediction: Prediction,
                      model: str, data_requests: int,
                      sources_queried: tuple = (),
                      standalone: bool = False) -> AIAdjustment:
        max_adj = cfg_get(self.config, "ai_max_abs_adjustment", 0.08)
        allow_veto = cfg_get(self.config, "ai_allow_veto", True)
        quant = prediction.quant_prob

        requested = decision.get("adjusted_probability")
        veto = bool(decision.get("veto", False)) and allow_veto
        clamped = False
        if standalone:
            # No quant baseline → accept the AI's full-range estimate (only the
            # hard [0,1] guard applies). A null estimate means the AI declined to
            # price: publishing 0.5 (a coin flip) on a market the quant already
            # abstained on is itself a fabricated number — exactly what standalone
            # mode promises never to do. Signal "no estimate" (None) so the caller
            # skips the market instead (S4).
            if requested is None:
                applied = None
            else:
                requested = float(requested)
                applied = min(max(requested, 1e-4), 1 - 1e-4)
        elif requested is None:
            applied = quant
        else:
            requested = float(requested)
            lo, hi = quant - max_adj, quant + max_adj
            applied = min(max(requested, lo), hi)
            applied = min(max(applied, 1e-4), 1 - 1e-4)
            clamped = abs(applied - requested) > 1e-9

        return AIAdjustment(
            requested_prob=requested,
            applied_prob=applied,
            vetoed=veto,
            rationale=str(decision.get("rationale", ""))[:2000],
            confidence=float(decision.get("confidence", 0.5)),
            data_requests_made=data_requests,
            model=model,
            clamped=clamped,
            sources_queried=sources_queried,
            human_action_required=bool(decision.get("human_action_required", False)),
            human_action_description=str(
                decision.get("human_action_description", ""))[:2000],
            reasoning_human=str(decision.get("reasoning_human", ""))[:2000],
            summary=str(decision.get("summary", ""))[:200],
            key_points=tuple(
                str(k)[:200] for k in (decision.get("key_points") or [])
                if k)[:5],
            quant_flags=tuple(
                str(q)[:200] for q in (decision.get("quant_flags") or [])
                if q)[:3],
            evidence_used=tuple(
                str(e)[:200] for e in (decision.get("evidence_used") or [])
                if e)[:12],
            data_wishlist=tuple(self._clean_wishlist(
                decision.get("data_wishlist") or [])),
        )

    @staticmethod
    def _clean_wishlist(items: list) -> list[dict]:
        """Normalize wishlist items to the documented shape, dropping junk."""
        out: list[dict] = []
        for it in items:
            if not isinstance(it, dict) or not it.get("what"):
                continue
            out.append({
                "what": str(it.get("what", ""))[:300],
                "why": str(it.get("why", ""))[:500],
                "estimated_value": str(it.get("estimated_value", ""))[:300],
                "how_to_get": str(it.get("how_to_get", ""))[:300],
                "human_action_required": bool(it.get("human_action_required",
                                                     False)),
            })
            if len(out) >= 6:
                break
        return out
