"""Honest odds display: probability↔American conversions and the one-line
plain-English call the site shows."""

from niches.mlb.odds_display import (american_str, dec_to_american,
                                     prob_to_american, simple_call,
                                     stamp_display)


def test_prob_to_american_both_sides_of_even():
    assert prob_to_american(0.60) == -150
    assert prob_to_american(0.40) == 150
    assert prob_to_american(0.50) == -100
    assert prob_to_american(None) is None
    assert prob_to_american(1.0) is None


def test_dec_to_american():
    assert dec_to_american(1.67) == -149
    assert dec_to_american(2.30) == 130
    assert dec_to_american(2.0) == 100
    assert dec_to_american(None) is None
    assert dec_to_american(0.9) is None


def test_american_str_always_signed():
    assert american_str(-150) == "-150"
    assert american_str(130) == "+130"
    assert american_str(None) == ""


def test_simple_call_reads_like_a_sentence():
    s = simple_call("Logan Webb under 5.5 strikeouts", 0.68, -213, -150)
    assert s == ("Logan Webb under 5.5 strikeouts — we make it 68% "
                 "(fair -213); books say -150 → value on our side")


def test_simple_call_pass_grade_says_so():
    s = simple_call("Bryce Miller over 5.5 strikeouts", 0.56, -127, -154,
                    grade="pass")
    assert "we pass" in s


def test_simple_call_degrades_without_book_price():
    s = simple_call("X over 1.5 hits", 0.62, -163, None)
    assert s.endswith("(fair -163)")
    assert simple_call("X over 1.5 hits", None, None, None) is None


def test_stamp_display_only_touches_priced_cards():
    priced = {"player": "Logan Webb", "market_type": "player_strikeouts",
              "side": "NO", "line": 5.5, "threshold_mode": "over",
              "grade": "prime",
              "evidence": {"calibrated_prob": 0.68, "offered_dec": 1.67}}
    bare = {"player": "X", "market_type": "player_hits", "side": "YES",
            "evidence": {}}
    stamp_display([priced, bare])
    assert priced["calibrated_prob"] == 0.68
    assert priced["fair_american"] == -213
    assert priced["book_american"] == -149
    assert "Logan Webb under 5.5 strikeouts" in priced["simple_call"]
    assert "calibrated_prob" not in bare and "simple_call" not in bare
