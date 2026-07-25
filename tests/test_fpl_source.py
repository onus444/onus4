"""The FPL source normalizes the official API's payloads into the plain
records the EPL model reads: players with per-90 raw material (minutes, xG,
xA, saves) + the availability signal, per-gameweek history, and fixtures —
all defensively (a missing field is None, never a crash)."""

from data_sources.fpl_api import FPLSource


def _src():
    return FPLSource(None)


def _bootstrap():
    return {"kind": "bootstrap", "data": {
        "element_types": [{"id": 1, "singular_name_short": "GKP"},
                          {"id": 4, "singular_name_short": "FWD"}],
        "teams": [{"id": 11, "name": "Manchester City", "short_name": "MCI"}],
        "events": [{"id": 1, "name": "Gameweek 1",
                    "deadline_time": "2026-08-15T10:00:00Z",
                    "finished": False}],
        "elements": [
            {"id": 355, "first_name": "Erling", "second_name": "Haaland",
             "web_name": "Haaland", "team": 11, "element_type": 4,
             "minutes": 2580, "starts": 29, "goals_scored": 27, "assists": 5,
             "expected_goals": "24.31", "expected_assists": "4.12",
             "expected_goal_involvements": "28.43", "saves": 0,
             "clean_sheets": 0, "status": "a", "news": "",
             "chance_of_playing_next_round": None},
            {"id": 500, "first_name": "Big", "second_name": "Keeper",
             "web_name": "Keeper", "team": 11, "element_type": 1,
             "minutes": 3420, "starts": 38, "goals_scored": 0, "assists": 1,
             "expected_goals": "0.05", "expected_assists": "0.3",
             "expected_goal_involvements": "0.35", "saves": 101,
             "clean_sheets": 13, "status": "i",
             "news": "Knee injury - Expected back 15 Sep",
             "chance_of_playing_next_round": 0},
        ]}}


def test_bootstrap_players_carry_the_model_inputs_and_availability():
    rows = _src().normalize(_bootstrap())
    players = {r["player_id"]: r for r in rows
               if r["record_type"] == "player"}
    h = players[355]
    assert h["player"] == "Erling Haaland" and h["position"] == "FWD"
    assert h["xg"] == 24.31 and h["xa"] == 4.12 and h["xgi"] == 28.43
    assert h["minutes"] == 2580 and h["goals"] == 27
    assert h["availability"] == "active" and h["news"] is None

    gk = players[500]
    assert gk["position"] == "GKP" and gk["saves"] == 101
    # The injury report, soccer edition: flag + human note + stated chance.
    assert gk["availability"] == "out"
    assert "Knee injury" in gk["news"] and gk["chance_next"] == 0

    teams = [r for r in rows if r["record_type"] == "team"]
    gws = [r for r in rows if r["record_type"] == "gameweek"]
    assert teams[0]["short_name"] == "MCI"
    assert gws[0]["deadline_time"] == "2026-08-15T10:00:00Z"


def test_element_summary_yields_per_gw_and_past_season_rows():
    raw = {"kind": "element_summary", "player_id": 355, "data": {
        "history": [{"round": 1, "fixture": 9, "was_home": True,
                     "opponent_team": 3, "minutes": 90, "goals_scored": 2,
                     "assists": 0, "saves": 0, "expected_goals": "1.4",
                     "expected_assists": "0.1",
                     "kickoff_time": "2026-08-15T14:00:00Z"}],
        "history_past": [{"season_name": "2025/26", "minutes": 2580,
                          "goals_scored": 27, "assists": 5, "saves": 0,
                          "expected_goals": "24.31",
                          "expected_assists": "4.12"}]}}
    rows = _src().normalize(raw)
    gw = next(r for r in rows if r["record_type"] == "player_gw")
    assert gw["gw"] == 1 and gw["was_home"] is True and gw["xg"] == 1.4
    past = next(r for r in rows if r["record_type"] == "player_season")
    assert past["season"] == "2025/26" and past["goals"] == 27   # the priors


def test_fixtures_and_defensive_degradation():
    raw = {"kind": "fixtures", "data": [
        {"id": 9, "event": 1, "kickoff_time": "2026-08-15T14:00:00Z",
         "team_h": 11, "team_a": 3, "finished": False,
         "team_h_difficulty": 2, "team_a_difficulty": 5}]}
    fx = _src().normalize(raw)[0]
    assert fx["home_team_id"] == 11 and fx["away_difficulty"] == 5

    # Dead feed / junk payloads → empty, never a crash.
    assert _src().normalize(None) == []
    assert _src().normalize({"kind": "bootstrap", "data": None}) == []
    assert _src().normalize({"kind": "element_summary", "data": {}}) == []
    rows = _src().normalize({"kind": "bootstrap",
                             "data": {"elements": [{"id": 1}]}})
    p = rows[0]
    assert p["player_id"] == 1 and p["xg"] is None \
        and p["availability"] == "active"
