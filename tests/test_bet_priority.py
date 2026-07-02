"""bet_priority: structural predictability of bet TYPES (not individual props).

Pins the strategic ordering (strikeouts the template winner, hits+runs+RBIs the
most external-actor-dependent), the shrunk empirical blend (a tiny settled
sample barely moves a type; a season of results moves it), and the per-angle
stamping the board/feed read."""

from bet_priority import (DEFAULT_STRUCTURAL, predictability_tier,
                          rank_bet_types, score_bet_types,
                          stamp_predictability)


def test_structural_ordering_matches_the_readme_analysis():
    scores = score_bet_types()
    # Strikeouts are the template winner; total bases / H+R+RBI trail everything.
    ranked = [e["market_type"] for e in rank_bet_types(scores)]
    assert ranked[0] == "player_strikeouts"
    assert ranked[-1] == "player_hits_runs_rbis"
    assert scores["player_total_bases"]["score"] \
        < scores["player_hits"]["score"]
    # Every known type is scored and tiered.
    assert set(scores) == set(DEFAULT_STRUCTURAL)
    assert scores["player_strikeouts"]["tier"] == "high"
    assert scores["player_hits_runs_rbis"]["tier"] == "low"


def test_small_settled_sample_barely_moves_the_prior():
    # 3 settled bets of catastrophic ROI: the shrinkage keeps the score near the
    # structural prior (never overreact to a tiny sample).
    base = score_bet_types()["player_strikeouts"]["score"]
    scores = score_bet_types(roi_rows=[
        {"market_type": "player_strikeouts", "side": "YES", "bets": 3,
         "roi": -0.5}])
    moved = scores["player_strikeouts"]["score"]
    assert moved < base                       # it does register...
    assert base - moved < 0.10                # ...but only slightly


def test_large_settled_sample_converges_on_reality():
    # A season of losing total-bases angles drags the type down hard; a winning
    # record lifts it. The loop closes: empirical truth over structural guess.
    losing = score_bet_types(roi_rows=[
        {"market_type": "player_total_bases", "side": "YES", "bets": 200,
         "roi": -0.30}])
    winning = score_bet_types(roi_rows=[
        {"market_type": "player_total_bases", "side": "YES", "bets": 200,
         "roi": 0.30}])
    base = score_bet_types()["player_total_bases"]["score"]
    assert losing["player_total_bases"]["score"] < base - 0.10
    assert winning["player_total_bases"]["score"] > base + 0.10


def test_calibration_gap_feeds_the_empirical_read():
    # Same ROI, but a well-calibrated type outscores a badly-miscalibrated one.
    honest = score_bet_types(
        calibration_rows=[{"market_type": "player_hits", "games": 100,
                           "gap": 0.01}])
    dishonest = score_bet_types(
        calibration_rows=[{"market_type": "player_hits", "games": 100,
                           "gap": 0.20}])
    assert honest["player_hits"]["score"] > dishonest["player_hits"]["score"]


def test_roi_rows_aggregate_across_sides():
    scores = score_bet_types(roi_rows=[
        {"market_type": "player_home_run", "side": "YES", "bets": 40,
         "roi": 0.2},
        {"market_type": "player_home_run", "side": "NO", "bets": 60,
         "roi": -0.1}])
    assert scores["player_home_run"]["bets"] == 100


def test_predictability_tier_lookup():
    assert predictability_tier("player_strikeouts") == "high"
    assert predictability_tier("not_a_type") is None
    assert predictability_tier(None) is None


def test_stamp_predictability_annotates_cards_in_place():
    cards = [{"market_type": "player_strikeouts"},
             {"market_type": "player_hits_runs_rbis"},
             {"market_type": "mystery_type"}]
    stamp_predictability(cards)
    assert cards[0]["predictability_tier"] == "high"
    assert 0.0 < cards[0]["predictability_score"] <= 1.0
    assert cards[1]["predictability_tier"] == "low"
    assert "predictability_tier" not in cards[2]   # unknown → no false claim
