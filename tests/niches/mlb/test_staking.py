"""Staking: edge / EV / Kelly, and the wiring that prices an angle vs the market."""

import types

from niches.mlb.staking import assess, attach_staking


def test_positive_edge_is_a_sized_bet():
    # Model 60% vs a 50% market line → real edge, +EV, a Kelly stake.
    a = assess(0.60, 0.50, kelly_cap=0.25, bankroll_units=100.0, min_edge=0.03)
    assert a["edge_vs_market"] == 0.10
    assert a["ev_pct"] > 0
    assert a["kelly_fraction"] > 0
    assert a["stake_units"] > 0
    assert a["bet_recommended"] is True


def test_no_edge_is_not_a_bet():
    a = assess(0.50, 0.52, min_edge=0.03)
    assert a["edge_vs_market"] < 0
    assert a["kelly_fraction"] == 0.0
    assert a["bet_recommended"] is False


def test_kelly_is_capped():
    a = assess(0.95, 0.50, kelly_cap=0.25)
    assert a["kelly_fraction"] == 0.25       # huge edge, but capped


def test_bad_inputs_return_empty():
    assert assess(0.6, 0.0) == {}
    assert assess(None, 0.5) == {}


def test_attach_prices_the_bet_side():
    # A FADE (NO) angle is priced on the UNDER: model says event 30%, market 45%
    # → betting the under is model 70% vs market 55% → a bet.
    thesis = types.SimpleNamespace(
        player="Cold Carl", market_type="player_total_bases", side="NO",
        model_prob=0.30, evidence={}, features={})
    consensus = types.SimpleNamespace(
        for_player=lambda p, m: {"prob": 0.45, "point": 1.5, "books": 5})
    cfg = types.SimpleNamespace(mlb_kelly_fraction_cap=0.25,
                                mlb_bankroll_units=100.0, mlb_min_bet_edge=0.03)
    attach_staking([thesis], {"mlb_prop_consensus": consensus}, cfg)
    assert thesis.evidence["bet_recommended"] is True
    assert thesis.evidence["edge_vs_market"] > 0
    assert thesis.evidence["market_line"] == 1.5


def test_attach_noop_without_consensus():
    thesis = types.SimpleNamespace(
        player="X", market_type="player_hits", side="YES", model_prob=0.6,
        evidence={}, features={})
    attach_staking([thesis], {}, types.SimpleNamespace())
    assert "edge_vs_market" not in thesis.evidence
