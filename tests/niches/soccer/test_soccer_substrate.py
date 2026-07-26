"""The EPL substrate: the league spec pins the verified identifiers, the
labels map the modeled props to Odds-API keys / nouns / settlement fields,
the ESPN adapter parses an unknown-vocabulary box defensively, and the data
ledger records which layers were warm."""

from niches.soccer.data_ledger import layers_present
from niches.soccer.espn_data import SoccerData, _stat_index
from niches.soccer.labels import STATS, SoccerLabels
from niches.soccer.league import EPL


def test_league_spec_matches_the_probe_verified_identifiers():
    assert EPL.key == "epl" and EPL.espn_league == "eng.1"
    assert EPL.espn_sport == "soccer"
    # The E0 probe confirmed a 3-outcome h2h on soccer_epl (win/draw/win).
    assert EPL.odds_sport_key == "soccer_epl" and EPL.three_way is True
    assert EPL.market_type("shots_on_target") == "epl_player_shots_on_target"


def test_labels_map_every_modeled_prop_end_to_end():
    L = SoccerLabels(EPL)
    assert len(L.market_types) == len(STATS)
    keys = L.odds_api_keys()
    assert keys["epl_player_shots_on_target"] == "player_shots_on_target"
    assert keys["epl_player_goal"] == "player_goal_scorer_anytime"
    assert keys["epl_player_saves"] == "player_saves"
    # The goalscorer prop is a yes/no at-least call; the rest are O/U lines.
    assert L.threshold_mode("epl_player_goal") == "at_least"
    assert L.threshold_mode("epl_player_shots") == "over"
    assert L.stat_noun("epl_player_saves") == "saves"
    assert L.bet_type_label("epl_player_goal") == "Anytime Goalscorer"
    assert "over 1.5 shots on target" in L.angle_call_label({
        "player": "Erling Haaland", "side": "YES", "line": 1.5,
        "threshold_mode": "over",
        "market_type": "epl_player_shots_on_target"})


def test_settlement_reads_the_box_and_abstains_when_absent():
    L = SoccerLabels(EPL)
    box = {"sh": 4.0, "sot": 2.0, "goals": 1.0, "ast": 0.0, "saves": None}
    assert L.actual_value("epl_player_shots_on_target", box) == 2.0
    assert L.actual_value("epl_player_goal", box) == 1.0
    assert L.actual_value("epl_player_assists", box) == 0.0
    # A missing stat abstains (None) rather than scoring a fabricated zero.
    assert L.actual_value("epl_player_saves", box) is None
    assert L.actual_value("epl_player_shots", None) is None


def test_box_parsing_accepts_alias_vocabularies_and_abstains_on_unknown():
    # ESPN's soccer column names vary; the index accepts the known aliases…
    idx = _stat_index(["MIN", "Shots", "Shots on Goal", "G", "A", "SV"], None)
    assert idx["min"] == 0 and idx["sh"] == 1 and idx["sot"] == 2
    assert idx["goals"] == 3 and idx["ast"] == 4 and idx["saves"] == 5
    # …falls back to camelCase keys…
    idx2 = _stat_index(None, ["minutes", "totalShots", "shotsOnTarget"])
    assert idx2["sot"] == 2
    # …and abstains entirely on a vocabulary it doesn't recognize.
    assert _stat_index(["Zorp", "Blat"], ["quux"]) == {}


class _RosterSrc:
    """ESPN stand-in serving the SOCCER summary shape: per-player stats under
    `rosters`, as self-describing {name, abbreviation, displayValue} dicts."""

    def get(self, q):
        if q.get("kind") == "summary":
            return {"rosters": [{
                "team": {"id": "359"},
                "roster": [
                    {"athlete": {"id": "9", "displayName": "Haaland"},
                     "starter": True,
                     "position": {"abbreviation": "F"},
                     "stats": [
                         {"name": "minutes", "abbreviation": "MIN",
                          "displayValue": "90"},
                         {"name": "shotsTotal", "abbreviation": "SH",
                          "value": 5, "displayValue": "5"},
                         {"name": "shotsOnTarget", "abbreviation": "ST",
                          "value": 3, "displayValue": "3"},
                         {"name": "totalGoals", "abbreviation": "G",
                          "value": 2, "displayValue": "2"},
                         {"name": "goalAssists", "abbreviation": "A",
                          "value": 0, "displayValue": "0"}]},
                    {"athlete": {"id": "1", "displayName": "Keeper"},
                     "starter": True,
                     "position": {"abbreviation": "G"},
                     "stats": [
                         {"name": "minutes", "displayValue": "90"},
                         {"name": "saves", "abbreviation": "SV",
                          "value": 4, "displayValue": "4"}]}]}]}
        return []


def test_adapter_parses_the_soccer_rosters_shape_by_stat_NAME():
    """Soccer summaries name each stat, so there is no column-index guessing
    — this is the primary settlement path."""
    lines = {ln["player"]: ln
             for ln in SoccerData(_RosterSrc(), EPL).box_player_lines("1")}
    h = lines["Haaland"]
    assert h["min"] == 90 and h["sh"] == 5 and h["sot"] == 3
    assert h["goals"] == 2 and h["ast"] == 0
    assert h["team_id"] == 359 and h["starter"] is True and h["played"]
    assert lines["Keeper"]["saves"] == 4


class _RealSrc:
    """The EXACT payload shape the E0 probe captured from a played match
    (2026-05-24): 14 self-describing stats per player, and notably NO minutes
    field anywhere in ESPN's soccer feed."""

    _FIELDS = (("appearances", "APP", "Appearances"),
               ("foulsCommitted", "FC", "Fouls Committed"),
               ("foulsAgainst", "FA", "Fouls Against"),
               ("ownGoals", "OG", "Own Goals"),
               ("redCards", "RC", "Red Cards"),
               ("substituteAppearances", "SUB", "Substitute Appearances"),
               ("yellowCards", "YC", "Yellow Cards"),
               ("goalsConceded", "GA", "Goals Against"),
               ("saves", "SV", "Saves"),
               ("shotsFaced", "SHF", "Shots Faced"),
               ("goalAssists", "A", "Assists"),
               ("shotsOnTarget", "SOG", "Shots On Goal"),
               ("totalGoals", "G", "Total Goals"),
               ("totalShots", "SHOT", "Shots"))

    def _entry(self, pid, name, starter, values):
        return {"athlete": {"id": pid, "displayName": name},
                "starter": starter,
                "stats": [{"name": n, "abbreviation": a, "displayName": d,
                           "displayValue": str(values.get(a, 0))}
                          for n, a, d in self._FIELDS]}

    def get(self, q):
        if q.get("kind") != "summary":
            return []
        return {"rosters": [{"team": {"id": "371"}, "roster": [
            # A keeper, exactly as probed: APP=1, SV=3, everything else 0.
            self._entry("281564", "Mads Hermansen", True,
                        {"APP": 1, "SV": 3}),
            # A striker who featured and produced.
            self._entry("355", "Erling Haaland", True,
                        {"APP": 1, "SHOT": 5, "SOG": 3, "G": 2, "A": 1}),
            # An UNUSED substitute: no appearance at all.
            self._entry("999", "Bench Warmer", False, {}),
        ]}]}


def test_the_probed_field_names_settle_every_modeled_prop():
    """The confirmed ESPN soccer contract: totalShots/SHOT, shotsOnTarget/SOG,
    totalGoals/G, goalAssists/A, saves/SV — all matched by name."""
    L = SoccerLabels(EPL)
    lines = {ln["player"]: ln
             for ln in SoccerData(_RealSrc(), EPL).box_player_lines("740971")}

    h = lines["Erling Haaland"]
    assert h["sh"] == 5 and h["sot"] == 3 and h["goals"] == 2
    assert h["ast"] == 1 and h["played"] is True
    # Straight through the labels layer to a settled value, per prop.
    assert L.actual_value("epl_player_shots_on_target", h) == 3.0
    assert L.actual_value("epl_player_shots", h) == 5.0
    assert L.actual_value("epl_player_goal", h) == 2.0
    assert L.actual_value("epl_player_assists", h) == 1.0

    k = lines["Mads Hermansen"]
    assert L.actual_value("epl_player_saves", k) == 3.0
    # A meaningful ZERO settles as 0.0, never as "missing" (the falsiness bug).
    assert L.actual_value("epl_player_goal", k) == 0.0
    assert k["played"] is True                    # APP=1, despite no minutes

    # ESPN's soccer feed carries NO minutes — so the played flag rides on
    # appearances, and an unused sub is correctly NOT played (settlement
    # voids his props rather than scoring a fabricated zero).
    assert h.get("min") is None
    assert lines["Bench Warmer"]["played"] is False


class _Src:
    """ESPN stand-in serving one match summary in the parallel-array shape."""

    def get(self, q):
        if q.get("kind") == "summary":
            return {"boxscore": {"players": [{
                "team": {"id": "359"},
                "statistics": [{
                    "labels": ["MIN", "SH", "SOT", "G", "A", "SV"],
                    "athletes": [
                        {"athlete": {"id": "1", "displayName": "Haaland",
                                     "position": {"abbreviation": "F"}},
                         "starter": True,
                         "stats": ["90'", "5", "3", "2", "0", "0"]},
                        {"athlete": {"id": "2", "displayName": "Sub Guy"},
                         "starter": False,
                         "stats": ["--", "0", "0", "0", "0", "0"]}]}]}]}}
        return []


def test_adapter_parses_a_real_shaped_box_including_unplayed():
    lines = {ln["player"]: ln
             for ln in SoccerData(_Src(), EPL).box_player_lines("123")}
    h = lines["Haaland"]
    assert h["min"] == 90 and h["sh"] == 5 and h["sot"] == 3
    assert h["goals"] == 2 and h["played"] is True
    assert h["team_id"] == 359 and h["starter"] is True
    # An unused sub has no minutes → flagged unplayed (settlement voids
    # rather than scoring a fabricated zero).
    assert lines["Sub Guy"]["played"] is False


def test_data_ledger_records_the_warm_layers():
    ctx = {"opponent_env": {"x": 1}, "fixture_calendar": {"y": 2}}
    b = {"fpl_record": {"id": 355}, "prior_season": {"xg": 25.5},
         "box_sample": [1], "board_matched": True, "xi_confirmed": True}
    assert layers_present(ctx, b, appearances=6, line_source="consensus") == [
        "congestion", "consensus_line", "espn_box", "fpl", "fpl_history",
        "odds_board_3way", "opponent_env", "prior_season", "xi_confirmed"]
    # A cold build reports an honest short list (never faked).
    assert layers_present({}, {}, appearances=0, line_source="model") == []
