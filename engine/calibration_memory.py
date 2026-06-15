"""Calibration-memory gating + AI-adjustment-basis classification.

S3 fix (auditor): the researcher prompt was handed raw calibration memory such
as "AI adjustments hurt 4x vs helped 1x, brier 0.27, n=13", and the AI treated
it as a HARD behavioral constraint — suppressing refinements even when it had an
articulable data asymmetry. Two problems:

  1. n=13 is far too small to be statistically meaningful.
  2. The memory penalized ALL deviations equally, conflating "deviating with no
     information" (correctly bad) with "deviating with strong evidence
     asymmetry" (legitimate).

This module turns the calibration record into prompt text that is *descriptive*
below a minimum sample size and only *prescriptive* once there is enough data to
be a real constraint. It is data-driven (reads the ledger's calibration stats),
so any niche can use it — no niche-specific logic lives here (SRP).
"""

from __future__ import annotations

# Below this many settled samples the calibration record is informational only,
# never a hard "defer to the quant" instruction.
MINIMUM_SAMPLE_FOR_HARD_GUIDANCE = 30


def build_calibration_memory_text(stats: dict | None) -> str:
    """Construct the calibration-memory paragraph for the researcher prompt.

    ``stats`` is the dict shape returned by
    ``MarketMemory.get_recent_calibration`` — ``{n, brier, ai_helped, ai_hurt,
    ...}`` — or ``None``.
    """
    n = int((stats or {}).get("n", 0) or 0)
    if not stats or n == 0:
        return ("No calibration history yet for this niche/market_type. "
                "Use your best judgment based on the evidence.")

    brier = stats.get("brier")
    helped = int(stats.get("ai_helped", 0) or 0)
    hurt = int(stats.get("ai_hurt", 0) or 0)
    brier_str = f"{brier:.2f}" if isinstance(brier, (int, float)) else "n/a"

    if n < MINIMUM_SAMPLE_FOR_HARD_GUIDANCE:
        return (f"Calibration history is thin (n={n}). Brier={brier_str}, "
                f"AI helped/hurt = {helped}/{hurt}. This is informational "
                f"only — too few samples to be a hard constraint. Trust your "
                f"evidence-based reasoning.")

    return (f"Calibration history (n={n}): Brier={brier_str}, AI helped/hurt = "
            f"{helped}/{hurt}. If your adjustment is information-free (no "
            f"specific evidence asymmetry), prefer restraint. If you have "
            f"articulable evidence asymmetry (e.g. roster confirmed, recent "
            f"form, H2H), make the adjustment despite the calibration record.")


# Adjustment-basis labels — tracked separately in calibration so the dashboard
# can show two Brier numbers (evidence-backed vs information-free adjustments).
EVIDENCE_BACKED = "evidence_backed"
INFORMATION_FREE = "information_free"
DECLINED = "declined"


def classify_adjustment_basis(evidence_used, adjustment_magnitude: float,
                              threshold: float = 0.03) -> str:
    """Classify an AI adjustment by whether it was backed by evidence.

      * ``declined``        — the AI did not move the quant (|Δ| below
        ``threshold``); restraint, not a deviation.
      * ``evidence_backed`` — a real adjustment WITH cited evidence.
      * ``information_free`` — a real adjustment with NO cited evidence (the
        kind the calibration record correctly penalizes).
    """
    if adjustment_magnitude < threshold:
        return DECLINED
    has_evidence = bool(evidence_used) and len(list(evidence_used)) > 0
    return EVIDENCE_BACKED if has_evidence else INFORMATION_FREE
