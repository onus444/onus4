"""Attribution grades each model ingredient on its own settled record: a factor
that beats its own forecast earns 'earning', one that over-promises earns
'unreliable' + a bounded dampener, thin samples get honest numbers but no
verdict, and the miss taxonomy names WHY the misses missed."""

import random

from props_core.attribution import (DAMP_FLOOR, apply_dampeners,
                                    attribution_report, dampeners,
                                    factor_report, miss_report)


def _row(*, side="YES", model_prob=0.60, call_hit=1, evidence=None,
         projected=None, actual=None, cleared_by=None):
    return {"side": side, "model_prob": model_prob, "call_hit": call_hit,
            "evidence": evidence or {}, "projected": projected,
            "actual": actual, "cleared_by": cleared_by}


def _fired_rows(n, hit_rate, predicted=0.60, key="pace_factor", value=1.10):
    """n settled rows where the factor FIRED, hitting at exactly hit_rate,
    interleaved so both holdout halves see the same rate."""
    k = round(n * hit_rate)
    hits = [1] * k + [0] * (n - k)
    random.Random(7).shuffle(hits)
    return [_row(model_prob=predicted, call_hit=h, evidence={key: value})
            for h in hits]


def test_over_promising_factor_is_unreliable_and_earns_a_dampener():
    rows = _fired_rows(100, hit_rate=0.50, predicted=0.60)   # gap = -0.10
    rep = factor_report(rows)
    entry = next(e for e in rep if e["key"] == "pace_factor")
    assert entry["n"] == 100
    assert entry["verdict"] == "unreliable"
    assert entry["gap"] == -0.10
    damp = dampeners(rep)
    assert 0.5 <= damp["pace_factor"] < 1.0          # bounded trust cut
    assert damp["pace_factor"] == 0.75               # 1 + (-0.10 * 2.5)


def test_outperforming_factor_is_earning_with_no_dampener():
    rows = _fired_rows(100, hit_rate=0.70, predicted=0.60)   # gap = +0.10
    rep = factor_report(rows)
    entry = next(e for e in rep if e["key"] == "pace_factor")
    assert entry["verdict"] == "earning"
    assert dampeners(rep) == {}                       # earning is never dampened


def test_thin_sample_reports_numbers_but_no_verdict():
    rows = _fired_rows(30, hit_rate=0.40, predicted=0.60)    # awful, but n<60
    entry = factor_report(rows)[0]
    assert entry["n"] == 30 and "verdict" not in entry
    assert dampeners(factor_report(rows)) == {}       # no verdict → no dampener


def test_sign_flip_across_halves_is_neutral_noise():
    # First half hits everything, second half misses everything: the overall
    # gap is ~0 and the halves disagree → neutral, never a verdict from noise.
    rows = ([_row(model_prob=0.60, call_hit=1, evidence={"pace_factor": 1.1})] * 50
            + [_row(model_prob=0.60, call_hit=0, evidence={"pace_factor": 1.1})] * 50)
    entry = factor_report(rows)[0]
    assert entry["verdict"] == "neutral"


def test_no_side_calls_are_graded_in_call_space():
    # A NO call at model_prob .40 predicts ITSELF at .60; if the fades hit 60%
    # the factor is perfectly calibrated (gap 0), not -20 points.
    rows = _fired_rows(80, hit_rate=0.60, predicted=0.40)
    for r in rows:
        r["side"] = "NO"
    entry = factor_report(rows)[0]
    assert entry["predicted"] == 0.60 and abs(entry["gap"]) < 1e-9


def test_unfired_neutral_factors_never_enter_a_report():
    rows = [_row(evidence={"pace_factor": 1.0, "rest_factor": 1.005})] * 50
    assert factor_report(rows) == []                  # nothing fired, no rows


def test_dampener_floor_holds_for_a_catastrophic_factor():
    rows = _fired_rows(100, hit_rate=0.25, predicted=0.65)   # gap = -0.40
    damp = dampeners(factor_report(rows))
    assert damp["pace_factor"] == DAMP_FLOOR          # floored, never silenced


def test_apply_dampeners_pulls_multipliers_toward_neutral_only():
    factors = {"pace_factor": 1.20, "usage_factor": 0.90, "steam_move": -0.08,
               "projected_minutes": 31.0}
    out = apply_dampeners(factors, {"pace_factor": 0.5, "usage_factor": 0.75,
                                    "steam_move": 0.5,
                                    "projected_minutes": 0.5})
    assert out["pace_factor"] == 1.10                 # 1 + 0.5*(1.20-1)
    assert out["usage_factor"] == 0.925               # 1 + 0.75*(0.90-1)
    assert out["steam_move"] == -0.04                 # signed scales directly
    assert out["projected_minutes"] == 31.0           # not gradable → untouched
    assert factors["pace_factor"] == 1.20             # input never mutated


def test_miss_report_splits_projection_vs_line_and_near_vs_blowout():
    rows = [
        # Projection miss, near: projected over the line, actual landed under
        # by half a unit (line = actual - cleared_by = 15.5).
        _row(call_hit=0, projected=17.0, actual=15.0, cleared_by=-0.5),
        # Line miss, blowout: projection correctly UNDER the line, our over
        # call still lost by a mile.
        _row(call_hit=0, projected=14.0, actual=11.0, cleared_by=-4.5),
        # A hit — misses only.
        _row(call_hit=1, projected=20.0, actual=22.0, cleared_by=2.5),
    ]
    rep = miss_report(rows)
    assert rep["n"] == 2
    assert rep["projection_misses"] == 1 and rep["line_misses"] == 1
    assert rep["near_misses"] == 1 and rep["blowout_misses"] == 1


def test_full_report_shape_and_dampeners_always_computed():
    rows = _fired_rows(100, hit_rate=0.50, predicted=0.60)
    rep = attribution_report(rows)
    assert rep["settled"] == 100
    assert rep["factors"][0]["key"] == "pace_factor"
    assert set(rep["misses"]) == {"n", "projection_misses", "line_misses",
                                  "near_misses", "blowout_misses"}
    # Dampeners live in the report even though applying them is config-gated.
    assert rep["dampeners"] == {"pace_factor": 0.75}


def test_rows_missing_grading_fields_are_skipped_not_fatal():
    rows = [_row(model_prob=None, evidence={"pace_factor": 1.1}),
            {"side": "YES", "evidence": {"pace_factor": 1.1}},   # no call_hit
            _row(evidence={"pace_factor": "bad"})]
    assert factor_report(rows) == []
    assert attribution_report([])["settled"] == 0
