"""Phase-5 trust signals: line_move computed at maturation (oriented to our
side), the recent hit-rate stat (pure + wired through MLB workload and the
basketball builder), and the MLB opponent-injury read."""

import pytest

from props_core.hit_rate import hit_rate_display, hit_rate_vs_line
from store.market_memory import MarketMemory


# ------------------------------------------------------------- hit-rate core
def test_hit_rate_counts_and_displays_side_aware():
    vals = [7, 4, 6, 8, 3, 6, 5, 9, 2, 7, 11]      # 11 values → window 10
    rate = hit_rate_vs_line(vals, 5.5)
    assert rate == (6, 10)
    assert hit_rate_display(rate, "YES") == "cleared in 6 of last 10"
    assert hit_rate_display(rate, "NO") == "stayed under in 4 of last 10"
    assert hit_rate_vs_line([7, 4], 5.5) is None    # <3 games → abstain
    assert hit_rate_vs_line(vals, None) is None
    assert hit_rate_display(None) is None


def test_hit_rate_at_least_mode_counts_the_boundary():
    assert hit_rate_vs_line([2, 2, 3], 2, threshold_mode="at_least") == (3, 3)
    assert hit_rate_vs_line([2, 2, 3], 2, threshold_mode="over") == (1, 3)


# ------------------------------------------------------------ line move
def _card(prob, firm=False):
    card = {"game_pk": 9, "player": "P", "player_id": 1, "player_team": "T",
            "market_type": "player_strikeouts", "side": "NO", "line": 5.5,
            "line_label": "over 5.5 K", "confidence": 0.7, "headline": "h",
            "reasons": [], "market_prob": prob}
    if firm:                       # a priced card (staging is firm-aware)
        card["calibrated_prob"] = 1.0 - prob
    return card


def test_line_move_stamped_at_maturation_oriented_to_our_side():
    from output_feed.publisher import publish_game_angles
    mem = MarketMemory(":memory:")
    try:
        game = {"home_team": "H", "away_team": "A"}
        # Preliminary publish at market event prob 0.52 (we're on the UNDER).
        publish_game_angles(mem, game, [_card(0.52)], final=False)
        row = mem.output_feed.angles_for_game(9)[0]
        assert row["line_move"] is None                 # nothing to compare yet
        # Final publish (now priced): the market fell to 0.44 → moved TOWARD
        # our under.
        publish_game_angles(mem, game, [_card(0.44, firm=True)], final=True)
        row = mem.output_feed.angles_for_game(9)[0]
        assert row["stage"] == "final"
        assert row["line_move"] == pytest.approx(0.08)  # positive = toward us
        assert row["market_prob"] == 0.44
    finally:
        mem.close()


def test_line_move_none_without_prices():
    from store.repos.output_feed import _line_move
    assert _line_move("YES", None, 0.5) is None
    assert _line_move("YES", 0.5, 0.56) == pytest.approx(0.06)
    assert _line_move("NO", 0.5, 0.56) == pytest.approx(-0.06)


# ------------------------------------------------- MLB workload stamp
def test_workload_stamps_recent_line_rate_for_pitcher_props():
    from niches.mlb.workload import _recent_line_rate
    starts = [{"ip": 6.0, "strikeouts": 7}, {"ip": 5.0, "strikeouts": 4},
              {"ip": 6.33, "strikeouts": 6}, {"ip": 4.0, "strikeouts": 3}]
    ks = _recent_line_rate({"market_type": "player_strikeouts",
                            "threshold": 5.5, "threshold_mode": "over"},
                           starts)
    assert ks == (2, 4)                                 # 7 and 6 cleared 5.5
    outs = _recent_line_rate({"market_type": "player_pitcher_outs",
                              "threshold": 16.5, "threshold_mode": "over"},
                             starts)
    assert outs == (2, 4)                               # 18 and 19 outs cleared
    assert _recent_line_rate({"market_type": "player_hits",
                              "threshold": 0.5}, starts) is None


# ------------------------------------------------- MLB opponent injuries
def test_opp_injury_patch_counts_the_opponents_ruled_out():
    from niches.mlb.availability import opp_injury_patch
    ctx = {"mlb_team_injury_index": {
        "cincinnati reds": {"out": ["Star Bat", "Key Glove"]}}}
    meta = {"market_type": "player_strikeouts",
            "opponent_team_name": "Cincinnati Reds"}
    patch = opp_injury_patch(meta, ctx)
    assert patch["opp_injuries_out"] == 2
    assert "Star Bat" in patch["opp_out_names"]
    # Unknown opponent / clean report → no fake signal.
    assert opp_injury_patch({"opponent_team_name": "X"}, ctx) == {}
    assert opp_injury_patch(meta, {}) == {}


# ------------------------------------------------- basketball wiring
def test_basketball_cards_carry_the_hit_rate():
    from niches.basketball.labels import BasketballLabels
    from niches.basketball.league import WNBA
    from niches.basketball.thesis import BasketballAngle
    a = BasketballAngle(
        game_pk=1, player="Nneka Ogwumike", player_id=1, player_team="LAS",
        market_type="wnba_player_points", line=11.5, threshold_mode="over",
        side="YES", headline="h", model_prob=0.62, baseline=0.5,
        conviction=0.08, confidence=0.7,
        evidence={"recent_line_rate": [7, 10], "expected_points": 14.2})
    card = a.to_dict(BasketballLabels(WNBA))
    assert card["recent_hit_rate"] == "cleared in 7 of last 10"
