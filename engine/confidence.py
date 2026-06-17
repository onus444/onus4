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

    # 4. Track record: trust the MEASURED calibration only in proportion to how
    #    much settled data backs it, shrinking toward neutral (0.5) when the
    #    sample is thin. This is the fix for the universal-floor bug: the old
    #    formula multiplied sample_size_factor straight into a geometric mean, so
    #    a model with ZERO settled outcomes (sample_size_factor == 0) had its
    #    whole score zeroed to the 0.05 floor regardless of how complete its
    #    features were. A brand-new niche with full features and a sound method
    #    should report MODERATE confidence (its method is sound; it just hasn't
    #    earned a track record yet), not the same 0.05 a no-data guess gets.
    track_record = (calibration * sample_size_factor
                    + 0.5 * (1.0 - sample_size_factor))

    # 5. Geometric mean of what we can stand behind right now: how complete the
    #    inputs were and how trustworthy the (sample-weighted) track record is.
    #    A genuinely empty prediction (no features AND a proven-bad model) still
    #    floors at 0.05.
    overall = max(0.05, (feature_completeness * track_record) ** 0.5)

    return ConfidenceComponents(
        feature_completeness=feature_completeness,
        calibration=calibration,
        sample_size_factor=sample_size_factor,
        overall=overall,
        notes=notes,
    )


def _unit(x) -> float:
    """Clamp any value into [0, 1]; treat junk/None as 0.0."""
    try:
        return max(0.0, min(1.0, float(x)))
    except (TypeError, ValueError):
        return 0.0


# A quant confidence at or below this is an explicit abstention / "no signal"
# floor (it matches the decision layer's abstain floor and the chess field-prior
# floor). The AI's generic self-confidence must NOT rescue such a prediction
# into a committable decision — abstaining is the intended outcome there.
ABSTAIN_CONFIDENCE_FLOOR = 0.05


def effective_decision_confidence(quant_confidence,
                                  ai_confidence,
                                  sample_size_factor=None,
                                  min_quant_confidence: float
                                  = ABSTAIN_CONFIDENCE_FLOOR) -> float:
    """The confidence a DECISION should report/act on, combining the quant
    model's objective confidence with the AI researcher's own epistemic
    confidence.

    The reported confidence used to be the quant number alone, so a defensible,
    well-evidenced AI correction (ai_confidence 0.45) on a thin-track-record
    niche was published at the same low number as a no-data guess — untruthful.
    This lets the AI's self-assessed confidence RAISE the reported confidence
    when the AI actually ran, but only as far as the quant is unproven:
    influence fades to zero as the quant earns a settled-outcome track record
    (``sample_size_factor`` → 1), at which point the proven quant leads.

    Guardrails:
    - It can only ever raise toward the AI's confidence, never lower the quant's
      (a cautious AI self-score never tanks an otherwise-confident quant).
    - It will NOT lift a quant that is at/below the abstain floor
      (``min_quant_confidence``): a deliberate abstention or a floor-confidence
      base-rate prior must stay an abstention, not be rescued into a decision by
      the AI's generic confidence.
    - Returns the quant confidence unchanged when the AI didn't run
      (ai_confidence None).
    """
    q = _unit(quant_confidence)
    if ai_confidence is None or q <= min_quant_confidence:
        return q
    a = _unit(ai_confidence)
    ai_weight = 1.0 - _unit(sample_size_factor)
    return q + max(0.0, a - q) * ai_weight
