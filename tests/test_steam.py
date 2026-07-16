"""props_core.steam — the market's pre-tip move, acted on: steam against a
side demotes it from top billing; steam with it (or no read) changes nothing."""

from props_core.steam import STEAM_REASON, apply_steam_gate, steam_move


def test_steam_move_is_oriented_to_our_side():
    # Market over-prob rose 0.60 → 0.65: toward a YES, against a NO.
    assert steam_move("YES", 0.60, 0.65) == 0.05
    assert steam_move("NO", 0.60, 0.65) == -0.05
    assert steam_move("YES", None, 0.65) is None


def _card(side="YES", grade="prime", tier="top", market_prob=0.55):
    return {"player": "A", "market_type": "wnba_player_points", "side": side,
            "grade": grade, "pickem_tier": tier, "reasons": [],
            "evidence": {"market_prob": market_prob}}


def test_steam_against_demotes_grade_and_pickem_with_reason():
    card = _card(side="YES", market_prob=0.50)           # market fell 5 pts
    n = apply_steam_gate([card], {("A", "wnba_player_points"): 0.55})
    assert n == 1
    assert card["grade"] == "solid" and card["pickem_tier"] == "good"
    assert STEAM_REASON in card["reasons"]
    assert card["steam_move"] == -0.05


def test_steam_with_us_or_small_moves_change_nothing():
    with_us = _card(side="YES", market_prob=0.60)        # market came to us
    noise = _card(side="YES", market_prob=0.54)          # -1 pt: book noise
    n = apply_steam_gate([with_us, noise],
                         {("A", "wnba_player_points"): 0.55})
    assert n == 0
    for c in (with_us, noise):
        assert c["grade"] == "prime" and c["pickem_tier"] == "top"
        assert STEAM_REASON not in c["reasons"]
    assert with_us["steam_move"] == 0.05                 # still stamped


def test_no_prior_or_no_current_price_is_never_a_demotion():
    fresh = _card()
    unpriced = _card()
    unpriced["evidence"] = {}
    assert apply_steam_gate([fresh, unpriced], {}) == 0
    assert fresh["grade"] == "prime" and "steam_move" not in unpriced


def test_lower_tiers_are_never_touched():
    card = _card(grade="solid", tier="thin", market_prob=0.45)
    apply_steam_gate([card], {("A", "wnba_player_points"): 0.55})
    assert card["grade"] == "solid" and card["pickem_tier"] == "thin"
    assert STEAM_REASON in card["reasons"]               # still honest about it
