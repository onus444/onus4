"""MLB Stats API normalizer: empty responses get structured reasons; populated
responses map runs→points and surface ops/era in extras."""

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer


class _FakeSource:
    def __init__(self, team=None, pitcher=None, raises=False):
        self._team = team
        self._pitcher = pitcher
        self._raises = raises

    def get_team_season_stats(self, team_id, season=None):
        if self._raises:
            raise RuntimeError("api down")
        return self._team

    def get_pitcher_season_stats(self, player_id, season=None):
        return self._pitcher


def test_disabled_when_source_missing():
    ts = MLBStatsAPINormalizer(None).get_team_stats(147, 2026)
    assert ts.meta.is_empty and ts.meta.empty_reason == "disabled"
    assert ts.team_id == "147" and ts.season == 2026


def test_source_unavailable_on_exception():
    ts = MLBStatsAPINormalizer(_FakeSource(raises=True)).get_team_stats(147, 2026)
    assert ts.meta.is_empty and ts.meta.empty_reason == "source_unavailable"


def test_source_returned_empty_on_blank_dict():
    ts = MLBStatsAPINormalizer(_FakeSource(team={})).get_team_stats(147, 2026)
    assert ts.meta.is_empty and ts.meta.empty_reason == "source_returned_empty"


def test_season_no_data_yet_when_zero_games_no_runs():
    src = _FakeSource(team={"runs_scored": None, "runs_allowed": None,
                            "games_played": 0})
    ts = MLBStatsAPINormalizer(src).get_team_stats(147, 2026)
    assert ts.meta.is_empty and ts.meta.empty_reason == "season_no_data_yet"
    assert ts.has_runs_data() is False


def test_populated_maps_fields():
    src = _FakeSource(team={"runs_scored": 358, "runs_allowed": 300,
                            "games_played": 70, "wins": 40, "losses": 30,
                            "win_pct": 0.571, "ops": ".763", "era": 3.55,
                            "team_name": "Yankees", "season": 2026})
    ts = MLBStatsAPINormalizer(src).get_team_stats(147, 2026)
    assert not ts.meta.is_empty
    assert ts.points_scored == 358 and ts.points_allowed == 300
    assert ts.games_played == 70 and ts.wins == 40
    assert ts.extras["ops"] == ".763" and ts.extras["era"] == 3.55
    assert ts.has_runs_data() is True


def test_pitcher_stats_empty_and_populated():
    norm = MLBStatsAPINormalizer(_FakeSource(pitcher=None))
    empty = norm.get_pitcher_stats(0)
    assert empty.meta.is_empty and empty.meta.empty_reason == "entity_not_found"

    norm2 = MLBStatsAPINormalizer(_FakeSource(pitcher={"ERA": 2.8, "WHIP": 1.0,
                                                       "season": 2026}))
    ps = norm2.get_pitcher_stats(10, 2026)
    assert not ps.meta.is_empty
    assert ps.extras["ERA"] == 2.8 and ps.extras["WHIP"] == 1.0
