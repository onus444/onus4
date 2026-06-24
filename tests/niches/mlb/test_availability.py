"""Injury availability: OUT players are scratched (no angle), day-to-day warns."""

import types

from niches.mlb.availability import build_injury_index, injury_patch


def _espn(injuries_by_team):
    return types.SimpleNamespace(
        get_scoreboard=lambda: [{"home_id": 1, "away_id": 2}],
        get_team_injuries=lambda tid: injuries_by_team.get(tid, []))


def test_index_built_from_scoreboard_teams():
    espn = _espn({
        1: [{"player": "Aaron Judge", "status": "Day-To-Day",
             "description": "wrist"}],
        2: [{"player": "Mike Trout", "status": "10-Day IL", "description": "knee"}],
    })
    index = build_injury_index({"espn_api": espn})
    assert "aaron judge" in index and "mike trout" in index
    assert index["mike trout"]["status"] == "10-Day IL"


def test_out_player_is_scratched():
    ctx = {"mlb_injury_index": {"mike trout": {"status": "10-Day IL"}}}
    patch = injury_patch({"subject_player_name": "Mike Trout"}, ctx)
    assert patch["player_scratched"] is True
    assert "injury" in patch["scratch_reason"]


def test_day_to_day_only_warns():
    ctx = {"mlb_injury_index": {"aaron judge": {"status": "Day-To-Day"}}}
    patch = injury_patch({"subject_player_name": "Aaron Judge"}, ctx)
    assert "player_scratched" not in patch
    assert patch["injury_note"] == "listed Day-To-Day"


def test_healthy_player_unaffected():
    ctx = {"mlb_injury_index": {"mike trout": {"status": "Out"}}}
    assert injury_patch({"subject_player_name": "Healthy Hal"}, ctx) == {}


def test_no_espn_means_no_false_scratches():
    assert build_injury_index({}) == {}
    assert injury_patch({"subject_player_name": "X"}, {}) == {}
