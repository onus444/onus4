"""Sprint 7 §3: objective confidence scoring — boundary cases, sqrt softening,
geometric mean behavior."""

import math

import pytest

from engine.confidence import ConfidenceComponents, compute_confidence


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
    assert c.overall > 0.9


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


def test_geometric_mean_punishes_any_weak_component():
    # Strong features + proven calibration but ZERO samples → low overall,
    # because the geometric mean drags it down (and overall floors at 0.05).
    c = compute_confidence(
        required_features_present={"a": True, "b": True},
        historical_brier=0.05,
        settled_sample_size=0,
    )
    assert c.overall < 0.6     # not dominated by the strong feature score


def test_overall_has_a_floor():
    c = compute_confidence(
        required_features_present={"a": False},
        historical_brier=0.25,
        settled_sample_size=0,
    )
    assert c.overall >= 0.05


def test_as_dict_roundtrip():
    c = compute_confidence(required_features_present={"a": True},
                           historical_brier=0.1, settled_sample_size=30)
    d = c.as_dict()
    assert set(d) == {"feature_completeness", "calibration",
                      "sample_size_factor", "overall", "notes"}
    assert isinstance(d["notes"], list)
    assert isinstance(c, ConfidenceComponents)
