"""Market shrinkage: the model's probability defers to the de-vigged market at a
trust weight EARNED per (type, side) from settled ROI + CLV — the honest-edge fix
for the optimizer's curse (overshot model numbers dressed as +EV)."""

import types

import pytest

from niches.mlb.market_shrink import (_W_MAX, _W_MIN, _W_UNPROVEN, shrink,
                                      side_track, trust_weight)
from niches.mlb.staking import attach_staking


def test_unproven_side_defers_to_the_market():
    assert trust_weight(None) == _W_UNPROVEN
    assert trust_weight({}) == _W_UNPROVEN
    # Shrink at the unproven prior: mostly market.
    assert shrink(0.64, 0.55, _W_UNPROVEN) == pytest.approx(
        _W_UNPROVEN * 0.64 + (1 - _W_UNPROVEN) * 0.55, abs=1e-4)


def test_proven_winner_earns_trust_and_loser_loses_it():
    # Strikeout-UNDER-like record: +44% ROI over 57 priced bets → more trust.
    winner = trust_weight({"roi": 0.445, "bets": 57})
    # Strikeout-OVER-like record: −5.5% ROI over 51 bets → less than unproven.
    loser = trust_weight({"roi": -0.055, "bets": 51})
    assert winner > _W_UNPROVEN > loser
    assert _W_MIN <= loser < winner <= _W_MAX


def test_clv_sharpens_the_verdict():
    base = {"roi": 0.05, "bets": 60}
    with_good_clv = trust_weight({**base, "avg_clv": 0.03, "clv_bets": 40})
    with_bad_clv = trust_weight({**base, "avg_clv": -0.03, "clv_bets": 40})
    assert with_good_clv > with_bad_clv


def test_small_sample_barely_moves_trust():
    hot_week = trust_weight({"roi": 0.5, "bets": 5})
    assert abs(hot_week - _W_UNPROVEN) < 0.06     # 5 bets can't buy much


def test_side_track_assembles_roi_and_clv_by_type_side():
    track = side_track(
        [{"market_type": "player_strikeouts", "side": "YES",
          "roi": -0.055, "bets": 51}],
        [{"market_type": "player_strikeouts", "side": "YES",
          "avg_clv": -0.02, "bets": 11}])
    rec = track[("player_strikeouts", "YES")]
    assert rec["roi"] == -0.055 and rec["bets"] == 51
    assert rec["avg_clv"] == -0.02 and rec["clv_bets"] == 11


# ------------------------------------------------- integration through staking
def _thesis(side="YES", model_prob=0.64):
    return types.SimpleNamespace(
        player="Bryce Miller", market_type="player_strikeouts", side=side,
        model_prob=model_prob, evidence={}, features={})


def _cfg():
    return types.SimpleNamespace(mlb_kelly_fraction_cap=0.25,
                                 mlb_bankroll_units=100.0, mlb_min_bet_edge=0.03)


def test_the_bryce_miller_case_is_no_longer_a_recommended_bet():
    # The exact failure: model 64% on a strikeout over, market at 55%, and the
    # side's own ledger shows negative ROI. Post-shrink the edge must collapse
    # below the bar — no "+EV STRONG" label on a proven-loser side.
    t = _thesis()
    consensus = types.SimpleNamespace(
        for_player=lambda p, m: {"prob": 0.55, "point": 5.5, "books": 6})
    ctx = {"mlb_prop_consensus": consensus,
           "mlb_side_track": {("player_strikeouts", "YES"):
                              {"roi": -0.055, "bets": 51,
                               "avg_clv": -0.01, "clv_bets": 11}}}
    attach_staking([t], ctx, _cfg())
    assert t.evidence["bet_recommended"] is False
    assert t.evidence["calibrated_prob"] < 0.60     # honest number, not 64%
    assert t.evidence["shrink_weight"] < 0.30       # trusts itself LESS than unproven


def test_a_proven_sharp_side_keeps_a_real_edge():
    # Strikeout unders: +44.5% ROI — the model's under read survives shrinkage.
    t = _thesis(side="NO", model_prob=0.30)          # event 30% → under 70%
    consensus = types.SimpleNamespace(
        for_player=lambda p, m: {"prob": 0.42, "point": 5.5, "books": 6})
    ctx = {"mlb_prop_consensus": consensus,
           "mlb_side_track": {("player_strikeouts", "NO"):
                              {"roi": 0.445, "bets": 57,
                               "avg_clv": 0.039, "clv_bets": 11}}}
    attach_staking([t], ctx, _cfg())
    assert t.evidence["bet_recommended"] is True
    assert t.evidence["calibrated_prob"] > 0.62


def test_offered_price_ev_is_stamped_when_quoted():
    t = _thesis(side="NO", model_prob=0.30)
    consensus = types.SimpleNamespace(
        for_player=lambda p, m: {"prob": 0.42, "point": 5.5, "books": 6,
                                 "pos_dec": 2.30, "neg_dec": 1.72})
    ctx = {"mlb_prop_consensus": consensus,
           "mlb_side_track": {("player_strikeouts", "NO"):
                              {"roi": 0.445, "bets": 57}}}
    attach_staking([t], ctx, _cfg())
    # The NO side's offered decimal price is used for real-world EV.
    assert t.evidence["offered_dec"] == 1.72
    assert t.evidence["ev_pct_offered"] == pytest.approx(
        t.evidence["calibrated_prob"] * 1.72 - 1.0, abs=1e-4)
