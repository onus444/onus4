"""Angle grades: prime = honest post-shrink +EV on a side not working against
us; pass = -EV or a proven-negative side; solid = everything in between."""

from niches.mlb.angle_grade import (GRADE_PASS, GRADE_PRIME, GRADE_SOLID,
                                    grade_angle, proven_positive, stamp_grades)


def test_honest_plus_ev_on_clean_side_is_prime():
    ev = {"market_prob": 0.55, "edge_vs_market": 0.05, "bet_recommended": True}
    assert grade_angle(ev, None) == GRADE_PRIME
    assert grade_angle(ev, {"roi": 0.4, "bets": 57}) == GRADE_PRIME


def test_negative_ev_is_pass_even_when_model_likes_it():
    ev = {"market_prob": 0.55, "edge_vs_market": -0.02,
          "bet_recommended": False}
    assert grade_angle(ev, None) == GRADE_PASS


def test_proven_negative_side_is_pass_even_when_priced_plus_ev():
    # The strikeout-over trap: today's number says +EV, the side's own settled
    # record says it loses money — the record wins.
    ev = {"market_prob": 0.55, "edge_vs_market": 0.05, "bet_recommended": True}
    assert grade_angle(ev, {"roi": -0.055, "bets": 51}) == GRADE_PASS
    # Negative closing-line value at sample also disqualifies.
    assert grade_angle(ev, {"avg_clv": -0.02, "clv_bets": 25}) == GRADE_PASS


def test_thin_negative_record_does_not_condemn():
    ev = {"market_prob": 0.55, "edge_vs_market": 0.05, "bet_recommended": True}
    assert grade_angle(ev, {"roi": -0.3, "bets": 5}) == GRADE_PRIME


def test_unpriced_or_subbar_edge_is_solid():
    assert grade_angle({}, None) == GRADE_SOLID          # no market price
    ev = {"market_prob": 0.55, "edge_vs_market": 0.01,
          "bet_recommended": False}                       # under the bar
    assert grade_angle(ev, None) == GRADE_SOLID


def test_stamp_grades_reads_flat_card_fields():
    cards = [{"market_type": "player_strikeouts", "side": "YES",
              "market_prob": 0.55, "edge_vs_market": 0.05,
              "bet_recommended": True}]
    stamp_grades(cards, {("player_strikeouts", "YES"):
                         {"roi": -0.055, "bets": 51}})
    assert cards[0]["grade"] == GRADE_PASS


def test_proven_positive_needs_sample_and_roi():
    assert proven_positive({"roi": 0.445, "bets": 57}) is True
    assert proven_positive({"roi": 0.445, "bets": 10}) is False
    assert proven_positive({"roi": 0.01, "bets": 100}) is False
