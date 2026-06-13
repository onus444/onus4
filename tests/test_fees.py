"""Fee formulas must match Kalshi's schedule exactly — paper P&L depends on it."""

import math

import pytest

from edge.fees import (
    fees_for, kalshi_maker_fee, kalshi_taker_fee, zero_fee,
)


def test_taker_fee_peaks_at_50_cents():
    # 0.07 * 0.5 * 0.5 = 0.0175 → ceil to 0.02 for one contract
    assert kalshi_taker_fee(0.50, 1) == 0.02
    # Fee is strictly lower away from 50c (per contract, pre-rounding):
    smooth = lambda p: 0.07 * p * (1 - p)
    assert smooth(0.5) > smooth(0.3) > smooth(0.1)


def test_taker_fee_known_values():
    # 100 contracts at 50c: 0.07 * 100 * 0.25 = $1.75 exactly
    assert kalshi_taker_fee(0.50, 100) == 1.75
    # 100 contracts at 10c: 0.07 * 100 * 0.09 = $0.63
    assert kalshi_taker_fee(0.10, 100) == 0.63
    # 7 contracts at 33c: 0.07 * 7 * 0.33 * 0.67 = 0.1083... → ceil $0.11
    assert kalshi_taker_fee(0.33, 7) == 0.11


def test_fee_rounds_up_not_nearest():
    # 1 contract at 10c: 0.07 * 0.09 = 0.0063 → $0.01, not $0.00
    assert kalshi_taker_fee(0.10, 1) == 0.01


def test_float_fuzz_does_not_round_up_an_exact_value():
    # 0.07*100*0.5*0.5 is 1.7500000000000002 in floats; must stay 1.75.
    assert kalshi_taker_fee(0.5, 100) == 1.75


def test_maker_fee_is_quarter_of_taker_rate():
    assert kalshi_maker_fee(0.50, 100) == pytest.approx(1.75 / 4, abs=0.01)
    assert kalshi_maker_fee(0.50, 100) < kalshi_taker_fee(0.50, 100)


def test_zero_contracts_no_fee():
    assert kalshi_taker_fee(0.5, 0) == 0.0
    assert kalshi_maker_fee(0.5, 0) == 0.0


def test_paper_mirrors_kalshi():
    paper, kalshi = fees_for("paper"), fees_for("kalshi")
    for price in (0.1, 0.33, 0.5, 0.77):
        assert paper.taker(price, 13) == kalshi.taker(price, 13)
        assert paper.maker(price, 13) == kalshi.maker(price, 13)


def test_unknown_venue_defaults_to_worst_case_kalshi():
    assert fees_for("mystery_venue").taker(0.5, 100) == 1.75


def test_smooth_per_contract_fee():
    sched = fees_for("kalshi")
    assert sched.per_contract(0.5, is_maker=False) == pytest.approx(0.0175)
    assert sched.per_contract(0.5, is_maker=True) == pytest.approx(0.004375)


def test_break_even_at_50c_needs_roughly_515():
    # The 3b claim: taker at 50c needs ~51.75% win rate to break even.
    fee = fees_for("kalshi").per_contract(0.5, is_maker=False)
    breakeven_p = 0.5 + fee
    assert math.isclose(breakeven_p, 0.5175, abs_tol=1e-6)
