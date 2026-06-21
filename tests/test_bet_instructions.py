"""The two human sentences: decision summary + placement instruction."""

from __future__ import annotations

from engine.outcome_labels import OutcomeLabels
from engine.prediction import AIAdjustment, Prediction
from reporting.bet_instructions import decision_summary, placement_instruction
from venues.base import Market


def _market(yes_bid=0.58, yes_ask=0.62):
    return Market(market_id="KXMLB-1", venue="paper", title="t",
                  yes_bid=yes_bid, yes_ask=yes_ask)


def test_decision_summary_prefers_ai_summary():
    pred = Prediction(niche="mlb", market_id="m", venue="paper",
                      quant_prob=0.4, model_name="x",
                      rationale="quant says low")
    pred.ai_adjustment = AIAdjustment(
        requested_prob=0.3, applied_prob=0.3, vetoed=False, rationale="r",
        summary="Backing NO — he bats 8th and faces a high-K starter.")
    assert decision_summary(pred).startswith("Backing NO")


def test_decision_summary_falls_back_to_rationale():
    pred = Prediction(niche="mlb", market_id="m", venue="paper",
                      quant_prob=0.4, model_name="x",
                      rationale="Quant rates this at 40%.")
    assert decision_summary(pred) == "Quant rates this at 40%."


def test_decision_summary_collapses_to_one_sentence():
    pred = Prediction(niche="mlb", market_id="m", venue="paper",
                      quant_prob=0.4, model_name="x",
                      rationale="First idea here. Second idea ignored.")
    assert decision_summary(pred) == "First idea here."


def test_decision_summary_none_when_empty():
    pred = Prediction(niche="mlb", market_id="m", venue="paper",
                      quant_prob=0.4, model_name="x", rationale="")
    assert decision_summary(pred) is None


def test_placement_instruction_yes_uses_ask():
    out = placement_instruction("YES", 0.7, _market(yes_ask=0.62))
    assert "YES" in out and "62¢" in out and "Kalshi" in out


def test_placement_instruction_no_uses_one_minus_bid():
    # NO is bought at (1 - yes_bid) = 1 - 0.58 = 0.42 -> 42¢.
    out = placement_instruction("NO", 0.3, _market(yes_bid=0.58))
    assert "NO" in out and "42¢" in out


def test_placement_instruction_none_without_quote():
    assert placement_instruction("YES", 0.7,
                                 _market(yes_ask=None, yes_bid=None)) is None


def test_placement_instruction_names_side_with_labels():
    labels = OutcomeLabels(subject="DIAZ", yes="Díaz gets 2+",
                           no="Díaz does not get 2+")
    out = placement_instruction("NO", 0.3, _market(), labels)
    assert "Díaz does not get 2+" in out
