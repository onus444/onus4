"""Pitcher-outs prop: a hook-aware tail (NOT Poisson) over expected start length,
settled from the box-score outs line. Guards the model's shape, its abstention,
and the outs settlement path (direct field + innings-pitched fallback)."""

import types

import pytest

from data_sources.mlb_stats_api import _innings_to_outs, _parse_player_box
from niches.mlb.models.pitcher_outs import (MLBPitcherOutsModel, _normal_sf,
                                            _prob_over_outs)
from niches.mlb.models.poisson import poisson_over
from niches.mlb.thesis_outcomes import actual_value, thesis_won
from store.market_memory import MarketMemory


def _market(mid="KXMLBOUTS-1"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


def _ctx(mem, api=None):
    return {"memory": mem, "mlb_stats_api": api, "normalizers": {},
            "mlb_prop_consensus": None, "mlb_consensus_blend_weight": 0.0,
            "data_sources_consulted": []}


# ------------------------------------------------------------ tail shape
def test_prob_rises_with_expected_length():
    # A deeper expected start is monotonically likelier to clear the outs line.
    ps = [_prob_over_outs(3 * ip, 16.5, "over") for ip in (4.5, 5.3, 6.2, 7.0)]
    assert ps == sorted(ps)
    assert ps[0] < 0.25 and ps[-1] > 0.7        # back-end starter vs an ace


def test_tail_is_hook_aware_not_poisson():
    # The whole point: outs are NOT Poisson. Relative to a Poisson with the SAME
    # mean, the mixture must (a) thin the deep-outing RIGHT tail and (b) fatten
    # the early-exit LEFT tail (blow-up games a Poisson never sees).
    mean = 18.0                                  # ~6 IP
    right = _prob_over_outs(mean, 22.5, "over")   # going ~7.5+ innings
    assert right < poisson_over(mean, 22.5)       # right tail thinner
    left_model = 1.0 - _prob_over_outs(mean, 9.5, "over")   # P(<= ~3 IP)
    left_pois = 1.0 - poisson_over(mean, 9.5)
    assert left_model > left_pois                 # left tail fatter


def test_at_least_prices_one_out_higher_than_over():
    # "17+" (at_least 17) must price above "over 17" (18+) off the same length.
    at_least = _prob_over_outs(18.0, 17, "at_least")
    over = _prob_over_outs(18.0, 17, "over")
    assert at_least > over


def test_normal_sf_is_a_proper_survival():
    assert _normal_sf(10.0, 10.0, 3.0) == pytest.approx(0.5)
    assert _normal_sf(100.0, 10.0, 3.0) < 0.001
    assert _normal_sf(-100.0, 10.0, 3.0) > 0.999


# --------------------------------------------------------------- predict
class _WorkloadAPI:
    """Season stats only — the model's workload FALLBACK when the thesis didn't
    pre-stamp expected_ip."""
    def get_player_id(self, name):
        return 543037

    def get_pitcher_season_stats(self, pid, season=None):
        return {"player_id": pid, "K9": 9.0, "IP": 120.0, "games_started": 20}


def test_prices_from_thesis_stamped_expected_ip():
    mem = MarketMemory(":memory:")
    try:
        meta = {"market_type": "player_pitcher_outs",
                "subject_player_name": "Gerrit Cole", "subject_player_id": 543037,
                "threshold": 16.5, "threshold_mode": "over", "expected_ip": 6.4}
        pred = MLBPitcherOutsModel().predict(_market(), meta, _ctx(mem))
        assert pred is not None
        assert pred.features["expected_outs"] == pytest.approx(19.2, abs=1e-6)
        assert pred.quant_prob > 0.5             # a 6.4-IP starter clears 16.5
    finally:
        mem.close()


def test_falls_back_to_workload_profile_when_ip_absent():
    mem = MarketMemory(":memory:")
    try:
        # 120 IP / 20 GS = 6.0 IP per start, resolved from the season line.
        meta = {"market_type": "player_pitcher_outs",
                "subject_player_name": "Zack Wheeler", "threshold": 16.5,
                "threshold_mode": "over"}
        pred = MLBPitcherOutsModel().predict(
            _market(), meta, _ctx(mem, _WorkloadAPI()))
        assert pred is not None
        assert pred.features["expected_ip"] == pytest.approx(6.0, abs=1e-6)
    finally:
        mem.close()


def test_abstains_without_threshold_or_any_workload():
    mem = MarketMemory(":memory:")
    try:
        model = MLBPitcherOutsModel()
        # No threshold.
        assert model.predict(_market(), {
            "market_type": "player_pitcher_outs",
            "subject_player_name": "Gerrit Cole"}, _ctx(mem)) is None
        # No expected_ip AND no resolvable workload (no api) -> abstain, not guess.
        assert model.predict(_market(), {
            "market_type": "player_pitcher_outs",
            "subject_player_name": "Ghost", "threshold": 16.5}, _ctx(mem)) is None
    finally:
        mem.close()


# ------------------------------------------------------------ settlement
def test_actual_value_reads_pitching_outs():
    assert actual_value("player_pitcher_outs", {"pitching": {"outs": 20}}) == 20.0
    assert actual_value("player_pitcher_outs", {"batting": {"hits": 3}}) is None


def test_thesis_won_semantics_for_outs():
    # Over 16.5: 17 outs (5.2 IP) wins the back, loses the fade.
    assert thesis_won("YES", 16.5, "over", 20) is True
    assert thesis_won("YES", 16.5, "over", 14) is False
    assert thesis_won("NO", 16.5, "over", 14) is True      # pulled early -> fade wins


def test_innings_to_outs_fallback():
    assert _innings_to_outs("6.2") == 20         # 6 2/3 IP
    assert _innings_to_outs("5.0") == 15
    assert _innings_to_outs("0.1") == 1
    assert _innings_to_outs(None) is None


def test_box_line_stamps_outs_from_innings_when_no_direct_field():
    raw = {"home": {"players": {"ID543037": {"stats": {"pitching": {
        "strikeOuts": 7, "inningsPitched": "6.1"}}}}}}
    line = _parse_player_box(raw, 543037)
    assert line["pitching"]["outs"] == 19        # 6 1/3 IP = 19 outs
    # A direct outs field wins over the innings fallback.
    raw["home"]["players"]["ID543037"]["stats"]["pitching"]["outs"] = 18
    assert _parse_player_box(raw, 543037)["pitching"]["outs"] == 18
