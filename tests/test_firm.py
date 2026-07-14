"""props_core.firm — the firmness predicate. An angle is firm once a market
line has calibrated it (calibrated_prob set); otherwise it's an early read."""

from props_core.firm import FIRM_FIELD, is_firm


def test_calibrated_card_is_firm():
    assert is_firm({"calibrated_prob": 0.62}) is True


def test_early_read_is_not_firm():
    # model_prob populated (the honest early read) but no market-anchored price.
    assert is_firm({"model_prob": 0.58, "calibrated_prob": None}) is False
    assert is_firm({"model_prob": 0.58}) is False


def test_empty_or_none_is_not_firm():
    assert is_firm(None) is False
    assert is_firm({}) is False


def test_firm_field_is_the_calibrated_probability():
    assert FIRM_FIELD == "calibrated_prob"
    assert is_firm({FIRM_FIELD: 0.5}) is True
