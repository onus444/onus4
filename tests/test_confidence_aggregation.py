"""S3 fix: reported confidence is a weighted blend of quant + AI confidence,
not the cold-start geometric mean that floored everything to ~0.05."""

import pytest

from engine.confidence import compute_overall_confidence


def test_quant_only_when_ai_absent():
    val, comps = compute_overall_confidence(
        quant_confidence=0.42, ai_confidence=None, ai_adjustment_magnitude=0.0)
    assert val == pytest.approx(0.42)
    assert comps["aggregation_method"] == "quant_only"


def test_ai_refined_reflects_ai_confidence():
    # Cold-start quant (0.05) but the AI materially refined with good evidence.
    val, comps = compute_overall_confidence(
        quant_confidence=0.05, ai_confidence=0.6,
        ai_adjustment_magnitude=0.06, evidence_quality=0.9)
    assert comps["aggregation_method"] == "ai_refined"
    # 0.6*0.6 + 0.05*0.2 + 0.9*0.2 = 0.55 — dominated by AI, not floored.
    assert val == pytest.approx(0.6 * 0.6 + 0.05 * 0.2 + 0.9 * 0.2)
    assert val > 0.4


def test_ai_deferred_passes_ai_confidence_as_floor():
    # Small adjustment → defer, but the AI's confidence still lifts the floor
    # above the punished-to-zero quant value.
    val, comps = compute_overall_confidence(
        quant_confidence=0.05, ai_confidence=0.5,
        ai_adjustment_magnitude=0.0)
    assert comps["aggregation_method"] == "ai_deferred_with_floor"
    assert val == pytest.approx(max(0.05, 0.5 * 0.5))
    assert val > 0.05


def test_deferred_keeps_higher_quant_when_quant_dominates():
    val, _ = compute_overall_confidence(
        quant_confidence=0.7, ai_confidence=0.4,
        ai_adjustment_magnitude=0.01)
    assert val == pytest.approx(0.7)


def test_outputs_clamped_to_unit_interval():
    val, _ = compute_overall_confidence(
        quant_confidence=0.9, ai_confidence=0.95,
        ai_adjustment_magnitude=0.05, evidence_quality=1.0)
    assert 0.0 <= val <= 1.0


def test_components_record_all_inputs():
    _, comps = compute_overall_confidence(
        quant_confidence=0.3, ai_confidence=0.5,
        ai_adjustment_magnitude=0.04, evidence_quality=0.6)
    assert set(comps) >= {"quant_confidence", "ai_confidence",
                          "ai_adjustment_magnitude", "evidence_quality",
                          "aggregation_method"}
