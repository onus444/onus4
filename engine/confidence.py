"""Objective confidence scoring.

Turns 'how sure are we' into a measurable, auditable value computed from
named components. Used by all QuantModels.

Deliberately dependency-free: this module imports nothing from niches, Discord,
memory, or storage. Every input is passed in as a plain argument, so the score
is a pure function of measurable facts (which features were present, how the
model has performed on settled markets, how many samples back that record).
That keeps the "how sure are we" number honest and unit-testable in isolation.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ConfidenceComponents:
    feature_completeness: float   # 0-1
    calibration: float             # 0-1
    sample_size_factor: float      # 0-1
    overall: float                 # 0-1
    notes: list[str]               # short human-readable explanations

    def as_dict(self) -> dict:
        return {
            "feature_completeness": round(self.feature_completeness, 3),
            "calibration": round(self.calibration, 3),
            "sample_size_factor": round(self.sample_size_factor, 3),
            "overall": round(self.overall, 3),
            "notes": list(self.notes),
        }


def compute_confidence(
    required_features_present: dict[str, bool],
    optional_features_present: dict[str, bool] | None = None,
    historical_brier: float | None = None,
    settled_sample_size: int = 0,
    minimum_sample_for_full_credit: int = 30,
) -> ConfidenceComponents:
    """All inputs are measurable. No magic numbers.

    historical_brier: from settled markets of the same (niche, model, market_type).
    None = unproven (returns 0.5 neutral); 0.0 = perfect; 0.25 = no better than
    coin flip.
    """
    notes: list[str] = []

    # 1. Feature completeness (80% required, 20% optional).
    req = list(required_features_present.values())
    opt = list((optional_features_present or {}).values())
    if not req:
        feature_completeness = 0.5
        notes.append("no required features declared")
    else:
        req_score = sum(req) / len(req)
        opt_score = (sum(opt) / len(opt)) if opt else 1.0
        feature_completeness = 0.8 * req_score + 0.2 * opt_score
        missing_req = [k for k, v in required_features_present.items() if not v]
        if missing_req:
            notes.append(f"missing required: {', '.join(missing_req[:3])}")

    # 2. Calibration: map Brier to confidence. 0.0 brier → 1.0 conf,
    #                                          0.25 brier → 0.0 conf.
    if historical_brier is None or settled_sample_size < 5:
        calibration = 0.5
        notes.append(f"unproven model ({settled_sample_size} samples)")
    else:
        calibration = max(0.0, min(1.0, 1.0 - (historical_brier * 4)))
        if historical_brier < 0.18:
            notes.append(f"well-calibrated (brier {historical_brier:.3f})")
        elif historical_brier > 0.22:
            notes.append(f"weak calibration (brier {historical_brier:.3f})")

    # 3. Sample size factor (sqrt softens — even N=100 only beats N=30 modestly).
    sample_size_factor = min(
        1.0, settled_sample_size / max(1, minimum_sample_for_full_credit))
    sample_size_factor = sample_size_factor ** 0.5

    # 4. Geometric mean — missing any one component HURTS overall.
    overall = max(
        0.05,
        (feature_completeness * calibration * sample_size_factor) ** (1 / 3))

    return ConfidenceComponents(
        feature_completeness=feature_completeness,
        calibration=calibration,
        sample_size_factor=sample_size_factor,
        overall=overall,
        notes=notes,
    )


def compute_overall_confidence(
    quant_confidence: float,
    ai_confidence: float | None,
    ai_adjustment_magnitude: float,
    evidence_quality: float = 0.5,
) -> tuple[float, dict]:
    """Aggregate the quant + AI confidence signals into one reported value.

    The S3 fix (auditor): reported confidence was the geometric mean of the
    quant's independent components (``compute_confidence.overall``), which
    floored to ~0.05 on cold start (calibration=0.5, sample_size=0) regardless
    of how much the AI had refined the estimate. ``ai_confidence`` (0.15-0.6)
    was therefore decoupled from the number used for decisioning.

    The new contract: reported confidence is the BEST honest estimate of how
    much faith to put in the prediction, considering all inputs.

      * When the AI made a meaningful adjustment (|Δ| ≥ 0.03) it has done real
        epistemic work — its confidence dominates, blended toward evidence
        quality.
      * When the AI deferred (small/zero adjustment) the quant's confidence is
        the floor, but the AI's confidence still passes through as a lower-bound
        signal instead of being punished to ~0.

    Returns ``(confidence, components)`` where ``components`` records every
    input and the ``aggregation_method`` used (so the choice is auditable).
    """
    components: dict = {
        "quant_confidence": round(float(quant_confidence), 4),
        "ai_confidence": (round(float(ai_confidence), 4)
                          if ai_confidence is not None else None),
        "ai_adjustment_magnitude": round(float(ai_adjustment_magnitude), 4),
        "evidence_quality": round(float(evidence_quality), 4),
    }

    # AI never ran (or declined to refine) — the quant number stands.
    if ai_confidence is None:
        components["aggregation_method"] = "quant_only"
        return _clamp_unit(quant_confidence), components

    # The AI materially refined the estimate → weight its confidence heavily,
    # blended toward the quality of the evidence it actually cited.
    if ai_adjustment_magnitude >= 0.03:
        weighted = (ai_confidence * 0.6
                    + quant_confidence * 0.2
                    + evidence_quality * 0.2)
        components["aggregation_method"] = "ai_refined"
        return _clamp_unit(weighted), components

    # The AI deferred to the quant — but its honest "I'm at least this sure"
    # is still a real signal. The old geometric mean punished this to ~0.
    overall = max(quant_confidence, ai_confidence * 0.5)
    components["aggregation_method"] = "ai_deferred_with_floor"
    return _clamp_unit(overall), components


def _clamp_unit(x: float) -> float:
    return max(0.0, min(1.0, float(x)))
