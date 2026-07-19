"""The data audit grades each data layer on its measured contribution: a layer
whose presence beats its absence (within market type, both halves agreeing)
earns load_bearing; one that provably moves nothing earns inert; thin or
one-sided samples get honest counts and no verdict. The wishlist names the
layers misses were missing."""

from props_core.data_audit import (confidence_penalty, data_audit_report,
                                   layer_report)


def _row(hit, layers, market_type="player_points"):
    return {"market_type": market_type, "call_hit": hit,
            "evidence": {"layers_present": layers}}


import random


def _sample(n, layer, present_hit, absent_hit, market_type="player_points",
            base=("gamelog",)):
    """n rows per cell: presents hitting at present_hit, absents at
    absent_hit — seeded-shuffled so both chronological halves see roughly the
    same rates (a real bias survives the halves split; the test data should
    too)."""
    kp, ka = round(n * present_hit), round(n * absent_hit)
    rows = [_row(1 if i < kp else 0, list(base) + [layer], market_type)
            for i in range(n)]
    rows += [_row(1 if i < ka else 0, list(base), market_type)
             for i in range(n)]
    random.Random(7).shuffle(rows)
    return rows


def test_helpful_layer_earns_load_bearing_and_the_delta_is_honest():
    rows = _sample(60, "statcast", present_hit=0.62, absent_hit=0.50)
    rep = layer_report(rows)
    e = next(x for x in rep if x["layer"] == "statcast")
    assert e["present_n"] == 60 and e["absent_n"] == 60
    assert e["verdict"] == "load_bearing"
    assert abs(e["delta"] - 0.12) < 0.02
    # The always-present base layer has no absent cell → counts, no verdict.
    base = next(x for x in rep if x["layer"] == "gamelog")
    assert base["delta"] is None and "verdict" not in base


def test_useless_layer_at_scale_earns_inert():
    rows = _sample(100, "rotowire_dvp", present_hit=0.55, absent_hit=0.55)
    e = next(x for x in layer_report(rows) if x["layer"] == "rotowire_dvp")
    assert e["verdict"] == "inert"


def test_thin_sample_reports_counts_but_no_verdict():
    rows = _sample(15, "umpire", present_hit=0.8, absent_hit=0.4)   # < 40/cell
    e = next(x for x in layer_report(rows) if x["layer"] == "umpire")
    assert e["present_n"] == 15 and "verdict" not in e


def test_confounding_control_stratifies_within_market_type():
    """A layer present on an easy market and absent on a hard one looks great
    pooled — the stratified delta must see through it. Here presence adds
    NOTHING within either type (present == absent rate inside each type), so
    the delta must be ~0 even though pooled present-rows hit far more."""
    rows = []
    # Easy market: everyone hits 70%, layer present on all but a few.
    rows += _sample(30, "consensus", 0.70, 0.70, market_type="easy")
    # Hard market: everyone hits 40%.
    rows += _sample(30, "consensus", 0.40, 0.40, market_type="hard")
    e = next(x for x in layer_report(rows) if x["layer"] == "consensus")
    assert abs(e["delta"]) < 0.03                  # no fake pooled edge


def test_wishlist_flags_the_layer_misses_were_missing():
    # Misses lack the lineup layer far more often than hits do.
    rows = ([_row(1, ["gamelog", "lineup"]) for _ in range(40)]
            + [_row(1, ["gamelog"]) for _ in range(10)]
            + [_row(0, ["gamelog", "lineup"]) for _ in range(15)]
            + [_row(0, ["gamelog"]) for _ in range(35)])
    e = next(x for x in layer_report(rows) if x["layer"] == "lineup")
    assert e["miss_missing_rate"] == 0.7 and e["hit_missing_rate"] == 0.2


def test_confidence_penalty_counts_only_proven_missing_layers():
    report = [{"layer": "consensus", "verdict": "load_bearing"},
              {"layer": "statcast", "verdict": "load_bearing"},
              {"layer": "umpire", "verdict": "inert"},
              {"layer": "park"}]                     # no verdict
    # Missing both proven layers → 2 × 0.03; inert/no-verdict never penalize.
    assert confidence_penalty(["gamelog"], report) == 0.06
    assert confidence_penalty(["consensus", "statcast"], report) == 0.0
    # The cap bounds a data desert.
    many = [{"layer": f"l{i}", "verdict": "load_bearing"} for i in range(9)]
    assert confidence_penalty([], many) == 0.08
    assert confidence_penalty(None, None) == 0.0


def test_report_shape_and_empty_input():
    rep = data_audit_report([])
    assert rep == {"settled": 0, "layers": []}
    rows = _sample(10, "statcast", 0.6, 0.5)
    rep = data_audit_report(rows)
    assert rep["settled"] == len(rows) and rep["layers"]
