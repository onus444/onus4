"""staging: the pure final/preliminary classifier. Pins that only lineup-
independent (pitcher-strikeout) angles may publish early, that batter props are
held back until the final call, and the pending-caveat vocabulary."""

from niches.mlb.staging import (FINAL, PRELIMINARY, preliminary_eligible,
                                stage_card, stage_cards)


def _k(market_verdict="+EV"):
    return {"player": "Ace Starter", "market_type": "player_strikeouts",
            "side": "OVER", "market_verdict": market_verdict}


def _hr():
    return {"player": "Big Slugger", "market_type": "player_home_run",
            "side": "YES", "market_verdict": "+EV"}


def test_only_pitcher_props_are_preliminary_eligible():
    assert preliminary_eligible("player_strikeouts") is True
    assert preliminary_eligible("player_home_run") is False
    assert preliminary_eligible("player_hits") is False
    assert preliminary_eligible(None) is False


def test_final_makes_every_card_final_with_no_pending():
    assert stage_card(_k(), final=True) == (FINAL, [])
    assert stage_card(_hr(), final=True) == (FINAL, [])


def test_preliminary_k_carries_the_confirmed_lineup_caveat():
    stage, pending = stage_card(_k(), final=False)
    assert stage == PRELIMINARY
    assert pending == ["confirmed_lineup"]


def test_preliminary_without_a_market_line_flags_market_line_pending():
    stage, pending = stage_card(_k(market_verdict=None), final=False)
    assert stage == PRELIMINARY
    assert pending == ["confirmed_lineup", "market_line"]


def test_stage_cards_holds_back_batter_props_before_the_final_call():
    # Early window: only the pitcher-K angle goes out (preliminary); the HR angle
    # is withheld entirely — we don't publish a hitter who may not start.
    staged = stage_cards([_k(), _hr()], final=False)
    assert len(staged) == 1
    card, stage, pending = staged[0]
    assert card["market_type"] == "player_strikeouts"
    assert stage == PRELIMINARY and pending == ["confirmed_lineup"]


def test_stage_cards_publishes_everything_final_on_the_final_call():
    staged = stage_cards([_k(), _hr()], final=True)
    assert [s for _, s, _ in staged] == [FINAL, FINAL]
    assert all(pending == [] for _, _, pending in staged)


def test_stage_cards_empty_input():
    assert stage_cards([], final=False) == []
    assert stage_cards(None, final=True) == []
