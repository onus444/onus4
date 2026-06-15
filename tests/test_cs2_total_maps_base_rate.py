"""S3 fix: cs2_total_maps_v1 owns the empirical Bo3 deciding-map base rate
(~0.44) instead of a flat 0.50 prior, and shades it by team rating gap."""

import time

import pytest

from config.global_config import GlobalConfig
from niches.cs2.models.total_maps import (
    BO3_DECIDING_MAP_BASE_RATE,
    Cs2TotalMapsModel,
)
from venues.base import Market


def _market(threshold=2.5, direction="over"):
    return Market(market_id="KXCS2TOTALMAPS-x", venue="paper",
                  title="Will over 2.5 maps be played in alpha vs gamma match?",
                  yes_bid=0.45, yes_ask=0.55,
                  raw={"metadata": {"match_type": "total_maps",
                                    "threshold": threshold,
                                    "direction": direction}})


def _matches():
    now = time.time()
    out = []
    # alpha dominates; gamma loses to everyone → large rating gap.
    script = [("alpha", "beta", "alpha"), ("alpha", "gamma", "alpha"),
              ("beta", "gamma", "beta")] * 4
    for i, (a, b, w) in enumerate(script):
        out.append({"team_a": a, "team_b": b, "winner": w,
                    "played_at": now - i * 86400, "event_tier": 2,
                    "fetched_at": now})
    return out


def test_base_rate_when_no_rating_gap_available():
    model = Cs2TotalMapsModel(GlobalConfig())
    meta = {"match_type": "total_maps", "threshold": 2.5,
            "team_a": "alpha", "team_b": "gamma", "direction": "over"}
    pred = model.predict(_market(), meta, {"matches": [], "memory": None})
    assert pred.model_name == "cs2_total_maps_v1"
    assert pred.quant_prob == pytest.approx(BO3_DECIDING_MAP_BASE_RATE)
    assert pred.features["rating_gap"] is None


def test_rating_gap_lowers_over_probability():
    model = Cs2TotalMapsModel(GlobalConfig())
    meta = {"match_type": "total_maps", "threshold": 2.5,
            "team_a": "alpha", "team_b": "gamma", "direction": "over"}
    pred = model.predict(_market(), meta,
                         {"matches": _matches(), "memory": None})
    assert pred.features["rating_gap"] > 0
    # Lopsided matchup → stronger team sweeps more → fewer deciding maps.
    assert pred.quant_prob < BO3_DECIDING_MAP_BASE_RATE
    assert pred.features["prob_over"] < BO3_DECIDING_MAP_BASE_RATE


def test_under_direction_is_complement():
    model = Cs2TotalMapsModel(GlobalConfig())
    meta = {"match_type": "total_maps", "threshold": 2.5,
            "team_a": "alpha", "team_b": "gamma", "direction": "under"}
    pred = model.predict(_market(direction="under"), meta,
                         {"matches": [], "memory": None})
    assert pred.quant_prob == pytest.approx(1.0 - BO3_DECIDING_MAP_BASE_RATE)


def test_unsupported_threshold_falls_back_to_market_prior():
    model = Cs2TotalMapsModel(GlobalConfig())
    meta = {"match_type": "total_maps", "threshold": 3.5,
            "team_a": "alpha", "team_b": "gamma"}
    pred = model.predict(_market(threshold=3.5), meta,
                         {"matches": [], "memory": None})
    # Market mid is (0.45+0.55)/2 = 0.5; no empirical edge claimed.
    assert pred.quant_prob == pytest.approx(0.5)
    assert pred.confidence < 0.2
