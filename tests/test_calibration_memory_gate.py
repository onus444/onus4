"""S3 fix: the calibration record is informational below the minimum sample
size and prescriptive only once it's statistically meaningful — so a thin
record (e.g. n=13) can't be treated as a hard "never adjust" constraint."""

from engine.calibration_memory import (
    MINIMUM_SAMPLE_FOR_HARD_GUIDANCE,
    build_calibration_memory_text,
)


def test_no_history_is_judgment_call():
    text = build_calibration_memory_text({"n": 0})
    assert "No calibration history" in text
    assert "best judgment" in text


def test_none_stats_is_judgment_call():
    assert "No calibration history" in build_calibration_memory_text(None)


def test_thin_sample_is_informational_not_a_constraint():
    text = build_calibration_memory_text(
        {"n": 13, "brier": 0.27, "ai_helped": 1, "ai_hurt": 4})
    assert "n=13" in text
    assert "informational only" in text
    assert "too few samples to be a hard constraint" in text
    # Must NOT instruct hard deference.
    assert "prefer restraint" not in text


def test_large_sample_is_real_guidance():
    n = MINIMUM_SAMPLE_FOR_HARD_GUIDANCE + 10
    text = build_calibration_memory_text(
        {"n": n, "brier": 0.21, "ai_helped": 8, "ai_hurt": 20})
    assert f"n={n}" in text
    assert "prefer restraint" in text
    assert "articulable evidence asymmetry" in text


def test_boundary_below_threshold_is_informational():
    text = build_calibration_memory_text(
        {"n": MINIMUM_SAMPLE_FOR_HARD_GUIDANCE - 1, "brier": 0.2,
         "ai_helped": 5, "ai_hurt": 5})
    assert "informational only" in text
