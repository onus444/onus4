"""Sprint 7 §3: objective confidence scoring — boundary cases, sqrt softening,
geometric mean behavior."""

import math

import pytest

from engine.confidence import (
    ConfidenceComponents,
    compute_confidence,
    effective_decision_confidence,
)


def test_all_inputs_present_and_proven_is_high():
    c = compute_confidence(
        required_features_present={"a": True, "b": True},
        optional_features_present={"c": True},
        historical_brier=0.05,
        settled_sample_size=100,
    )
    assert c.feature_completeness == pytest.approx(1.0)
    assert c.calibration == pytest.approx(0.8)        # 1 - 0.05*4
    assert c.sample_size_factor == pytest.approx(1.0)
    # Proven + full features → sqrt(1.0 * track_record) where track_record == the
    # measured calibration (0.8) once fully sampled.
    assert c.overall == pytest.approx(0.8 ** 0.5)     # ≈ 0.894
    assert c.overall > 0.85


def test_missing_required_feature_lowers_completeness():
    c = compute_confidence(
        required_features_present={"a": True, "b": False, "c": False,
                                   "d": True},
        optional_features_present=None,
    )
    # 0.8 * (2/4) + 0.2 * 1.0 = 0.6
    assert c.feature_completeness == pytest.approx(0.6)
    assert any("missing required" in n for n in c.notes)


def test_no_required_features_is_neutral():
    c = compute_confidence(required_features_present={})
    assert c.feature_completeness == pytest.approx(0.5)
    assert any("no required features" in n for n in c.notes)


def test_unproven_model_is_neutral_calibration():
    c = compute_confidence(
        required_features_present={"a": True},
        historical_brier=None,
        settled_sample_size=0,
    )
    assert c.calibration == pytest.approx(0.5)
    assert any("unproven" in n for n in c.notes)


def test_small_sample_forces_neutral_calibration():
    # Even with a brier, fewer than 5 samples is 'unproven'.
    c = compute_confidence(
        required_features_present={"a": True},
        historical_brier=0.05,
        settled_sample_size=4,
    )
    assert c.calibration == pytest.approx(0.5)


def test_brier_to_calibration_boundaries():
    # 0.0 brier → 1.0 conf; 0.25 brier → 0.0 conf.
    perfect = compute_confidence(required_features_present={"a": True},
                                 historical_brier=0.0, settled_sample_size=30)
    coinflip = compute_confidence(required_features_present={"a": True},
                                  historical_brier=0.25, settled_sample_size=30)
    assert perfect.calibration == pytest.approx(1.0)
    assert coinflip.calibration == pytest.approx(0.0)


def test_calibration_is_clamped_to_unit_interval():
    worse = compute_confidence(required_features_present={"a": True},
                               historical_brier=0.5, settled_sample_size=30)
    assert worse.calibration == 0.0


def test_sqrt_softens_sample_size():
    # N=30 → 1.0; N=7.5 (quarter) → sqrt(0.25)=0.5, not 0.25.
    quarter = compute_confidence(required_features_present={"a": True},
                                 historical_brier=0.1,
                                 settled_sample_size=7,
                                 minimum_sample_for_full_credit=28)
    assert quarter.sample_size_factor == pytest.approx(math.sqrt(7 / 28),
                                                       abs=1e-9)


def test_sample_size_caps_at_one():
    c = compute_confidence(required_features_present={"a": True},
                           historical_brier=0.1, settled_sample_size=1000)
    assert c.sample_size_factor == 1.0


def test_unproven_model_with_full_features_is_moderate_not_floored():
    # Strong features but ZERO settled samples → the track record shrinks to the
    # neutral 0.5 prior (we can't yet judge calibration), so overall is MODERATE,
    # NOT the 0.05 no-data floor the old geometric-mean formula produced. This is
    # the universal-floor fix: a brand-new niche with complete inputs should be
    # able to report and act on a real confidence before any market settles.
    c = compute_confidence(
        required_features_present={"a": True, "b": True},
        historical_brier=0.05,
        settled_sample_size=0,
    )
    assert c.sample_size_factor == pytest.approx(0.0)
    # feature_completeness 1.0, track_record 0.5 → sqrt(0.5) ≈ 0.707.
    assert c.overall == pytest.approx(0.5 ** 0.5)
    assert c.overall > 0.5


def test_overall_has_a_floor():
    # Genuinely empty: a missing required feature AND a model proven to be no
    # better than a coin flip over a real sample → the floor (0.05).
    c = compute_confidence(
        required_features_present={"a": False},
        historical_brier=0.25,
        settled_sample_size=100,
    )
    assert c.overall == pytest.approx(0.05)


def test_effective_confidence_unchanged_when_ai_did_not_run():
    # ai_confidence None → the quant number is reported verbatim.
    assert effective_decision_confidence(0.42, None) == pytest.approx(0.42)


def test_effective_confidence_raises_unproven_quant_toward_ai():
    # Thin-but-real quant (above the abstain floor, sample_size_factor 0) + a
    # confident AI correction → the reported confidence rises toward the AI's,
    # instead of staying at the thin quant number.
    eff = effective_decision_confidence(0.10, 0.45, sample_size_factor=0.0)
    assert eff == pytest.approx(0.45)


def test_effective_confidence_does_not_rescue_an_abstention():
    # A quant at/below the abstain floor is an explicit "no signal": the AI's
    # generic confidence must NOT lift it into a committable decision.
    assert effective_decision_confidence(0.01, 0.90, 0.0) == pytest.approx(0.01)
    assert effective_decision_confidence(0.05, 0.90, 0.0) == pytest.approx(0.05)


def test_effective_confidence_defers_to_proven_quant():
    # Fully-sampled quant (sample_size_factor 1) → the AI cannot move it.
    eff = effective_decision_confidence(0.30, 0.90, sample_size_factor=1.0)
    assert eff == pytest.approx(0.30)


def test_effective_confidence_never_lowers_the_quant():
    # A cautious AI self-score never tanks an otherwise-confident quant.
    eff = effective_decision_confidence(0.70, 0.10, sample_size_factor=0.0)
    assert eff == pytest.approx(0.70)


def test_as_dict_roundtrip():
    c = compute_confidence(required_features_present={"a": True},
                           historical_brier=0.1, settled_sample_size=30)
    d = c.as_dict()
    assert set(d) == {"feature_completeness", "calibration",
                      "sample_size_factor", "overall", "notes"}
    assert isinstance(d["notes"], list)
    assert isinstance(c, ConfidenceComponents)
