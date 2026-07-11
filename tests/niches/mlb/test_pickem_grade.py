"""Pick'em grade: the probability lens for fixed-multiplier apps. A leg is graded
by how likely OUR side is to hit (calibrated prob), not the sportsbook price — so
a favorite the book priced against us can still be a top pick'em leg."""

from niches.mlb.pickem_grade import (TIER_GOOD, TIER_SKIP, TIER_THIN, TIER_TOP,
                                     pickem_call, pickem_tier, stamp_pickem)


def test_tier_scales_with_hit_probability():
    assert pickem_tier(0.68, 0.7) == TIER_TOP        # clears break-even, confident
    assert pickem_tier(0.59, 0.7) == TIER_GOOD       # over the 2-pick break-even
    assert pickem_tier(0.53, 0.7) == TIER_THIN       # around break-even
    assert pickem_tier(0.44, 0.7) == TIER_SKIP       # coin-flip-minus → leave off


def test_high_prob_but_low_confidence_is_not_top():
    assert pickem_tier(0.68, 0.40) == TIER_GOOD      # likely, but we're not sure


def test_nimmo_case_the_book_passed_is_a_strong_pickem_leg():
    # The exact inversion: 63% to hit. The sportsbook lens PASSED it (priced
    # -208 against us). On a fixed-multiplier app it's a good/strong leg.
    assert pickem_tier(0.63, 0.7) in (TIER_TOP, TIER_GOOD)


def test_proven_negative_side_is_skip_even_when_likely():
    assert pickem_tier(0.66, 0.7, {"roi": -0.055, "bets": 51}) == TIER_SKIP


def test_unpriced_leg_has_no_tier():
    assert pickem_tier(None, 0.7) is None             # no honest prob yet


def test_pickem_call_is_plain_no_odds():
    call = pickem_call("Javier Assad over 16.5 outs", 0.66, TIER_TOP)
    assert call == "Javier Assad over 16.5 outs — 66% to hit · top pick"
    assert "-" not in call.split("—")[1]              # no american odds leak
    assert pickem_call("x", None, TIER_TOP) is None


def test_stamp_reads_calibrated_prob_and_is_side_aware():
    cards = [
        {"player": "Logan Webb", "market_type": "player_strikeouts", "side": "NO",
         "line": 5.5, "threshold_mode": "over", "confidence": 0.7,
         "calibrated_prob": 0.68},
        {"player": "Nobody", "market_type": "player_hits", "side": "YES",
         "confidence": 0.7},                          # unpriced → skipped
    ]
    stamp_pickem(cards, {})
    assert cards[0]["pickem_tier"] == TIER_TOP
    assert "Logan Webb under 5.5 strikeouts — 68% to hit" in cards[0]["pickem_call"]
    assert "pickem_tier" not in cards[1]
