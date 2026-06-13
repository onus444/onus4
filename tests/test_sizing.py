import pytest

from edge.sizing import kelly_full, size_bet


def test_kelly_formula():
    # p=0.6, cost=0.5 → f* = 0.1/0.5 = 0.2
    assert kelly_full(0.6, 0.5) == pytest.approx(0.2)


def test_kelly_zero_without_edge():
    assert kelly_full(0.5, 0.5) == 0.0
    assert kelly_full(0.4, 0.5) == 0.0      # negative edge clamps to 0
    assert kelly_full(0.9, 1.0) == 0.0      # degenerate price


def test_fractional_kelly_and_caps(config):
    config.kelly_fraction = 0.25
    config.max_bet_fraction = 0.5           # effectively uncapped here
    config.min_bet_usd = 1.0
    res = size_bet(p=0.6, price=0.5, per_contract_fee=0.0, bankroll=1000,
                   config=config)
    # full kelly 0.2 * 0.25 = 5% of 1000 = $50 → 100 contracts at 50c
    assert res.contracts == 100
    assert res.stake_usd == pytest.approx(50.0)


def test_max_bet_fraction_cap(config):
    config.kelly_fraction = 1.0             # aggressive
    config.max_bet_fraction = 0.02          # hard cap wins
    res = size_bet(p=0.7, price=0.5, per_contract_fee=0.0, bankroll=1000,
                   config=config)
    assert res.capped_by == "max_bet_fraction"
    assert res.stake_usd <= 1000 * 0.02 + 0.5   # one-contract granularity


def test_market_capacity_cap(config):
    res = size_bet(p=0.7, price=0.5, per_contract_fee=0.0, bankroll=10_000,
                   config=config, remaining_market_capacity=5.0)
    assert res.capped_by == "market_exposure_cap"
    assert res.stake_usd <= 5.0


def test_below_min_bet_returns_zero(config):
    config.min_bet_usd = 10.0
    res = size_bet(p=0.51, price=0.5, per_contract_fee=0.0, bankroll=100,
                   config=config)
    assert res.contracts == 0
    assert res.capped_by in ("below_min_bet", "no_edge")


def test_fee_reduces_size(config):
    config.max_bet_fraction = 1.0
    no_fee = size_bet(p=0.6, price=0.5, per_contract_fee=0.0,
                      bankroll=1000, config=config)
    with_fee = size_bet(p=0.6, price=0.5, per_contract_fee=0.0175,
                        bankroll=1000, config=config)
    assert with_fee.full_kelly < no_fee.full_kelly
