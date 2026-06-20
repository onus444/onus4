"""Per-prop-type calibration tracks and live-tuned blend weights (#5)."""

import types

from niches.mlb.calibration import (blend_weight_for, blend_weight_overrides,
                                     prop_calibration_by_type,
                                     recommended_blend_weight)


class _Memory:
    def __init__(self, decisions):
        self._decisions = decisions

    def get_resolved_decisions(self, niche=None, limit=500):
        return self._decisions


def _cfg(**kw):
    base = dict(mlb_rolling_blend_weight=0.35, mlb_calibration_min_sample=5,
                mlb_blend_weight_strikeouts=None, mlb_blend_weight_hr=None,
                mlb_blend_weight_hits=None)
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_calibration_groups_by_type():
    decisions = [
        {"market_type": "player_strikeouts", "brier_contribution": 0.20,
         "correct": 1},
        {"market_type": "player_strikeouts", "brier_contribution": 0.30,
         "correct": 0},
        {"market_type": "player_home_run", "brier_contribution": 0.10,
         "correct": 1},
        {"market_type": "match_winner", "brier_contribution": 0.5},  # ignored
    ]
    cal = prop_calibration_by_type(_Memory(decisions))
    assert cal["player_strikeouts"]["n"] == 2
    assert cal["player_strikeouts"]["brier"] == 0.25
    assert "match_winner" not in cal


def test_recommended_weight_default_below_min_sample():
    assert recommended_blend_weight({"n": 3, "brier": 0.40}, 0.35, 5) == 0.35
    assert recommended_blend_weight(None, 0.35, 5) == 0.35


def test_recommended_weight_increases_on_poor_brier():
    # Well-calibrated → no change.
    assert recommended_blend_weight({"n": 30, "brier": 0.16}, 0.35, 5) == 0.35
    # Poor calibration → leans harder on rolling form, clamped.
    w = recommended_blend_weight({"n": 30, "brier": 0.40}, 0.35, 5)
    assert w > 0.35
    assert w <= 0.60


def test_overrides_uses_learned_weight():
    decisions = [{"market_type": "player_strikeouts",
                  "brier_contribution": 0.42, "correct": 0} for _ in range(10)]
    overrides = blend_weight_overrides(_Memory(decisions), _cfg())
    assert "player_strikeouts" in overrides
    assert overrides["player_strikeouts"] > 0.35


def test_operator_pin_wins():
    decisions = [{"market_type": "player_strikeouts",
                  "brier_contribution": 0.42, "correct": 0} for _ in range(10)]
    overrides = blend_weight_overrides(
        _Memory(decisions), _cfg(mlb_blend_weight_strikeouts=0.5))
    assert overrides["player_strikeouts"] == 0.5


def test_blend_weight_for_reads_context_then_default():
    ctx = {"config": _cfg(), "mlb_blend_weights": {"player_hits": 0.5}}
    assert blend_weight_for(ctx, "player_hits") == 0.5
    assert blend_weight_for(ctx, "player_home_run") == 0.35


def test_overrides_empty_without_memory():
    assert blend_weight_overrides(None, _cfg()) == {}
