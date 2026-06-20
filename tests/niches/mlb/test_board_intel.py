"""MLB board intel bullets for dashboard."""

from dashboard.data.mlb_board_format import enrichment_bullets_from_features
from niches.mlb.board_intel import game_intel_bullets, prop_opportunity_line


def test_game_intel_lists_state_and_props():
    game = {
        "game_pk": 1, "state": "pregame",
        "away_team": "Cubs", "home_team": "Pirates",
        "props": [{"actionable": True}, {"actionable": False}],
    }
    bullets = game_intel_bullets(game, None, {})
    assert any("PREGAME" in b for b in bullets)
    assert any("1 actionable" in b for b in bullets)


def test_enrichment_bullets_from_features():
    feats = {
        "lineup_confirmed": True, "expected_pa": 4.5,
        "platoon_factor": 1.06, "batter_bats": "L", "pitcher_throws": "R",
        "statcast_hr_factor": 1.12, "enrichment_present": ["lineup", "platoon"],
    }
    bullets = enrichment_bullets_from_features(feats)
    assert any("Lineup confirmed" in b for b in bullets)
    assert any("Platoon" in b for b in bullets)


def test_prop_opportunity_line():
    line = prop_opportunity_line({
        "player": "Paul Skenes", "label": "Pitcher Strikeouts",
        "line": 6.5, "direction": "YES", "model_prob": 0.68,
    })
    assert "Paul Skenes" in line
    assert "YES" in line
