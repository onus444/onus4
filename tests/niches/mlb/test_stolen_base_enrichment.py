"""Stolen-base enrichment: sprint speed, opposing-catcher arm, attempt success
— each a bounded multiplicative factor with a human-readable reason, each
degrading to absent, and a strict no-op for non-SB prop types."""

import types

from niches.mlb.stolen_base_enrichment import stolen_base_patch


class _API:
    """Stats API stand-in: lineup with a catcher, catcher CS line, season SB."""

    def __init__(self, cs_pct=0.10, sb=28, cs=4):
        self._cs_pct = cs_pct
        self._sb, self._cs = sb, cs

    def get_game_lineup(self, pk):
        return {"confirmed": True,
                "home": {"batting_order": [
                    {"player_id": 1, "name": "Some Hitter", "order": 1,
                     "position": "SS"},
                    {"player_id": 2, "name": "Weak Arm", "order": 7,
                     "position": "C"}], "pitcher_id": 90},
                "away": {"batting_order": [
                    {"player_id": 7, "name": "Speedy Pete", "order": 1,
                     "position": "CF"}], "pitcher_id": 91}}

    def get_catcher_caught_stealing(self, pid, season=None):
        assert pid == 2                       # the HOME catcher (subject away)
        return {"player_id": pid, "CS": 4, "SB_allowed": 36,
                "cs_pct": self._cs_pct}

    def get_batter_season_stats(self, pid, season=None):
        return {"SB": self._sb, "CS": self._cs, "G": 100}


class _Savant:
    def get_sprint_speed(self, name, season=None):
        return {"sprint_speed_fps": 30.0, "hp_to_1b": 4.1}


def _meta(**over):
    meta = {"market_type": "player_stolen_bases",
            "subject_player_name": "Speedy Pete", "subject_player_id": 7,
            "subject_player_team_id": 121, "matched_game_pk": 777}
    meta.update(over)
    return meta


def _game():
    return {"game_id": 777, "home_id": 147, "away_id": 121}


def test_full_stack_speed_catcher_success():
    ctx = {"mlb_stats_api": _API(), "pybaseball_source": _Savant()}
    patch = stolen_base_patch(_game(), _meta(), ctx)
    # Elite speed lifts (30 vs 27 league) …
    assert patch["sprint_speed_fps"] == 30.0
    assert patch["sb_speed_factor"] > 1.2
    # … a weak-armed catcher lifts …
    assert patch["opp_catcher_name"] == "Weak Arm"
    assert patch["sb_catcher_factor"] > 1.05
    # … and an 87% success runner keeps his green light.
    assert patch["sb_success_rate"] == 0.875
    assert patch["sb_success_factor"] > 1.0
    assert len(patch["sb_reasons"]) == 3


def test_strong_catcher_damps():
    ctx = {"mlb_stats_api": _API(cs_pct=0.40)}
    patch = stolen_base_patch(_game(), _meta(), ctx)
    assert patch["sb_catcher_factor"] < 0.9


def test_noop_for_other_prop_types():
    ctx = {"mlb_stats_api": _API(), "pybaseball_source": _Savant()}
    assert stolen_base_patch(_game(), _meta(market_type="player_hits"),
                             ctx) == {}


def test_each_layer_degrades_independently():
    # No Savant, no season attempts → only the catcher layer lands.
    ctx = {"mlb_stats_api": _API(sb=2, cs=1)}     # 3 attempts < the 5 minimum
    patch = stolen_base_patch(_game(), _meta(), ctx)
    assert "sb_speed_factor" not in patch
    assert "sb_success_factor" not in patch
    assert "sb_catcher_factor" in patch
    assert len(patch["sb_reasons"]) == 1


def test_no_lineup_yet_skips_the_catcher_layer():
    api = _API()
    api.get_game_lineup = lambda pk: None
    patch = stolen_base_patch(_game(), _meta(), {"mlb_stats_api": api,
                                                 "pybaseball_source": _Savant()})
    assert "sb_catcher_factor" not in patch
    assert "sb_speed_factor" in patch


def test_home_subject_reads_the_away_catcher():
    class _HomeAPI(_API):
        def get_game_lineup(self, pk):
            return {"confirmed": True,
                    "home": {"batting_order": [], "pitcher_id": None},
                    "away": {"batting_order": [
                        {"player_id": 5, "name": "Away Backstop",
                         "order": 8, "position": "C"}], "pitcher_id": None}}

        def get_catcher_caught_stealing(self, pid, season=None):
            assert pid == 5
            return {"cs_pct": 0.20}

    patch = stolen_base_patch(
        _game(), _meta(subject_player_team_id=147),   # the HOME team
        {"mlb_stats_api": _HomeAPI()})
    assert patch["opp_catcher_name"] == "Away Backstop"


def test_source_failures_never_raise():
    class _Broken:
        def get_sprint_speed(self, name, season=None):
            raise RuntimeError("savant down")

    api = _API()
    api.get_catcher_caught_stealing = lambda pid, season=None: (_ for _ in ()
                                                                ).throw(
        RuntimeError("api down"))
    patch = stolen_base_patch(_game(), _meta(),
                              {"mlb_stats_api": api,
                               "pybaseball_source": _Broken()})
    assert "sb_speed_factor" not in patch
    assert "sb_catcher_factor" not in patch
    assert isinstance(patch, dict)                    # degraded, not crashed
