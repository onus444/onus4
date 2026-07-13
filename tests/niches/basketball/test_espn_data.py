"""Basketball ESPN parsing: slate, box lines, roster, game log, injuries —
label-driven and defensive (a drifted shape degrades to empty/None, never a
crash or a misread column)."""

import types

from niches.basketball.espn_data import (BasketballData, _stat_index,
                                         _stat_value)
from niches.basketball.league import WNBA


# The documented, stable ESPN basketball box shape (one stat group per team).
_SUMMARY = {
    "header": {"competitions": [{"status": {"type": {"name": "STATUS_FINAL"}}}]},
    "boxscore": {"players": [
        {"team": {"id": "20"},
         "statistics": [{
             "labels": ["MIN", "FG", "3PT", "FT", "OREB", "DREB", "REB",
                        "AST", "STL", "BLK", "TO", "PF", "+/-", "PTS"],
             "athletes": [
                 {"athlete": {"id": "2529130", "displayName":
                              "Nneka Ogwumike"},
                  "starter": True,
                  "stats": ["31", "7-12", "1-3", "2-2", "1", "7", "8",
                            "3", "1", "0", "2", "2", "+7", "17"]},
                 {"athlete": {"id": "999", "displayName": "Bench Player"},
                  "didNotPlay": True, "stats": []},
             ]}]},
        {"team": {"id": "3"},
         "statistics": [{
             "labels": ["MIN", "FG", "3PT", "FT", "OREB", "DREB", "REB",
                        "AST", "STL", "BLK", "TO", "PF", "+/-", "PTS"],
             "athletes": [
                 {"athlete": {"id": "555", "displayName": "Rhyne Howard"},
                  "starter": True,
                  "stats": ["34:30", "6-15", "3-8", "3-3", "0", "4", "4",
                            "5", "2", "1", "3", "1", "-2", "18"]}]}]},
    ]},
}

_GAMELOG = {
    "labels": ["MIN", "FG", "3PT", "FT", "REB", "AST", "BLK", "STL", "PF",
               "TO", "PTS"],
    "categories": [{"events": [
        {"eventId": "e3", "stats": ["31", "7-12", "1-3", "2-2", "8", "3",
                                    "0", "1", "2", "2", "17"]},
        {"eventId": "e2", "stats": ["28", "5-9", "0-2", "4-4", "6", "2",
                                    "1", "0", "3", "1", "14"]},
        {"eventId": "e1", "stats": ["33", "8-14", "2-4", "1-1", "9", "4",
                                    "0", "2", "1", "3", "19"]},
    ]}],
}

_ROSTER = {"athletes": [
    {"id": "2529130", "displayName": "Nneka Ogwumike",
     "position": {"abbreviation": "F"}, "status": {"type": "active"}},
    {"items": [{"id": "555", "displayName": "Rhyne Howard",
                "position": {"abbreviation": "G"}}]},   # grouped shape
]}


class _Src:
    def get_game_summary(self, gid, sport=None, league=None):
        assert sport == "basketball" and league == "wnba"
        return _SUMMARY

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        return _GAMELOG

    def get_team_roster(self, tid, sport=None, league=None):
        return _ROSTER

    def get(self, q):
        if q.get("kind") == "scoreboard":
            assert q["sport"] == "basketball" and q["league"] == "wnba"
            return [{"record_type": "game", "game_id": "401736001",
                     "home_team": "Atlanta Dream", "away_team":
                     "Los Angeles Sparks", "home_team_id": "3",
                     "away_team_id": "20", "status": "STATUS_SCHEDULED"}]
        if q.get("kind") == "injuries":
            return [{"record_type": "injury", "player": "Star Guard",
                     "status": "Out", "description": "ankle"}]
        return []


def _data():
    return BasketballData(_Src(), WNBA)


def test_box_lines_parse_stats_starters_and_dnp():
    lines = _data().box_player_lines("401736001")
    nneka = next(ln for ln in lines if ln["player"] == "Nneka Ogwumike")
    assert nneka["player_id"] == 2529130 and nneka["team_id"] == 20
    assert nneka["starter"] is True and nneka["dnp"] is False
    assert (nneka["min"], nneka["pts"], nneka["reb"], nneka["ast"],
            nneka["tpm"]) == (31.0, 17.0, 8.0, 3.0, 1.0)
    howard = next(ln for ln in lines if ln["player"] == "Rhyne Howard")
    assert howard["min"] == 34.5                      # '34:30' → 34.5
    assert howard["tpm"] == 3.0                       # '3-8' → 3 made
    bench = next(ln for ln in lines if ln["player"] == "Bench Player")
    assert bench["dnp"] is True and bench["pts"] is None


def test_game_status_reads_the_header():
    assert _data().game_status("401736001") == "STATUS_FINAL"


def test_gamelog_rows_newest_first_with_made_counts():
    rows = _data().gamelog_rows(2529130)
    assert [r["pts"] for r in rows] == [17.0, 14.0, 19.0]
    assert [r["tpm"] for r in rows] == [1.0, 0.0, 2.0]
    assert rows[0]["event_id"] == "e3"


def test_roster_tolerates_flat_and_grouped_shapes():
    roster = _data().roster(3)
    names = {r["player"]: r for r in roster}
    assert names["Nneka Ogwumike"]["position"] == "F"
    assert names["Rhyne Howard"]["player_id"] == 555


def test_slate_and_injuries_scope_to_the_league():
    d = _data()
    assert d.slate()[0]["game_id"] == "401736001"
    assert d.team_injuries(3)[0]["status"] == "Out"


def test_unknown_labels_abstain_never_misread():
    # A drifted vocabulary yields no index → no stats parsed for the block.
    assert _stat_index(["XX", "YY"], None) == {}
    assert _stat_value(["31"], None) is None
    assert _stat_value(["--"], 0) is None


def test_source_failure_degrades_to_empty():
    class _Dead:
        def get_game_summary(self, *a, **k):
            raise RuntimeError("down")

        def get(self, q):
            raise RuntimeError("down")

    d = BasketballData(_Dead(), WNBA)
    assert d.box_player_lines("g") == []
    assert d.slate() == []
