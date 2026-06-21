"""Pure embed builders — phone-friendly layout, no network."""

import time

from edge.edge_engine import EdgeEngine
from engine.outcome_labels import OutcomeLabels
from engine.prediction import Prediction
from reporting.embeds.prediction import prediction_card
from reporting.embeds.pulse import pulse_card
from reporting.embeds.settlement import settlement_card
from venues.base import Market


def _market():
    return Market(market_id="KXMLB-1", venue="paper",
                  title="CLE @ MIL — MIL wins", yes_bid=0.58, yes_ask=0.62)


def _prediction():
    return Prediction(niche="mlb", market_id="KXMLB-1", venue="paper",
                      quant_prob=0.62, final_prob=0.68, confidence=0.41,
                      model_name="mlb_match_winner_v1")


def test_prediction_card_title_has_direction_and_pct(config):
    pred = _prediction()
    market = _market()
    decision = EdgeEngine(config).evaluate(pred, market, bankroll=1000)
    embed = prediction_card("mlb", pred, market, decision)
    assert "MLB" in embed["title"]
    assert "YES" in embed["title"]
    assert "68%" in embed["title"]
    assert any(f["name"] == "Call" for f in embed["fields"])


def test_prediction_card_has_kalshi_link_and_placement(config):
    """The card carries a clickable Kalshi link and the two human sentences."""
    pred = _prediction()
    pred.rationale = "MIL's bats are hot and the CLE starter is shaky."
    market = Market(
        market_id="KXMLBGAME-26JUN172005CLEMIL-MIL", venue="paper",
        title="CLE @ MIL — MIL wins", yes_bid=0.58, yes_ask=0.62,
        raw={"event_ticker": "KXMLBGAME-26JUN172005CLEMIL",
             "series_ticker": "KXMLBGAME"})
    decision = EdgeEngine(config).evaluate(pred, market, bankroll=1000)
    embed = prediction_card("mlb", pred, market, decision)
    assert embed.get("url") == ("https://kalshi.com/markets/"
                                "kxmlbgame/kxmlbgame-26jun172005clemil")
    desc = embed.get("description", "")
    assert "kalshi.com/markets" in desc           # clickable link line
    assert "To place it" in desc                  # baby-terms placement sentence
    assert "62¢" in desc                          # YES bought at the ask
    assert "hot" in desc                           # the decision sentence (why)


def test_settlement_card_shows_verdict():
    embed = settlement_card(
        "mlb", "KXMLB-1", True, 4.20, 0.68,
        title="CLE @ MIL",
        decision={"direction": "YES", "probability": 0.68, "correct": True,
                  "brier_contribution": 0.10})
    assert "Settled YES" in embed["title"]
    assert "correct" in embed["fields"][0]["value"]
    assert "Brier" in embed["fields"][0]["value"]


def test_prediction_card_labels_name_the_bet(config):
    """With outcome labels, a NO call names the subject so it isn't 'NO of what?'."""
    pred = Prediction(niche="mlb", market_id="KXMLB-1", venue="paper",
                      quant_prob=0.347, final_prob=0.347, confidence=0.41,
                      model_name="mlb_match_winner_v2")
    market = Market(market_id="KXMLBGAME-26JUN172005COLCHC-COL", venue="paper",
                    title="Colorado vs Chicago C Winner",
                    yes_bid=0.33, yes_ask=0.36)
    decision = EdgeEngine(config).evaluate(pred, market, bankroll=1000)
    labels = OutcomeLabels(subject="COL", yes="Colorado Rockies wins",
                           no="Colorado Rockies does not win")
    embed = prediction_card("mlb", pred, market, decision, labels)
    assert "NO" in embed["title"]
    call = next(f for f in embed["fields"] if f["name"] == "Call")
    assert "Colorado Rockies does not win" in call["value"]
    assert any("P(Colorado Rockies wins)" in f["name"] for f in embed["fields"])


def test_settlement_card_labels_name_the_outcome():
    """Settled NO reads as 'Colorado Rockies did not win', not a bare NO."""
    labels = OutcomeLabels(subject="COL", yes="Colorado Rockies wins",
                           no="Colorado Rockies does not win")
    embed = settlement_card(
        "mlb", "KXMLBGAME-26JUN172005COLCHC-COL", False, 0.0, 0.347,
        title="Colorado vs Chicago C Winner",
        decision={"direction": "NO", "probability": 0.347, "correct": True},
        labels=labels)
    assert "Settled NO — Colorado Rockies does not win" in embed["title"]
    verdict = next(f for f in embed["fields"] if f["name"] == "Verdict")
    assert "Colorado Rockies does not win" in verdict["value"]
    assert "correct" in verdict["value"]
    outcome = next(f for f in embed["fields"] if f["name"] == "Outcome")
    assert "Colorado Rockies does not win" in outcome["value"]


def test_pulse_card_compact():
    embed = pulse_card({
        "mode": "PAPER", "cash": 1000, "niches": ["chess", "mlb", "cs2"],
        "guardian": {"day_pnl": 0.0, "circuit_breaker_latched": False},
        "last_scans": {"chess": time.time() - 180, "mlb": time.time() - 60},
    })
    assert "alive" in embed["title"]
    assert "PAPER" in embed["title"]
    assert len(embed["fields"]) <= 3
