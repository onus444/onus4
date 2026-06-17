"""MLB total-runs model: Poisson over/under behaves sensibly given inputs."""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.models.total_runs import MLBTotalRunsModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market(mid="KXMLBTOTALRUNS-26JUN15LADNYM-8.5"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


class _FakeAPI:
    def __init__(self, team_stats):
        self._team_stats = team_stats

    def get_team_season_stats(self, team_id, season=None):
        return self._team_stats.get(team_id)


def _ctx(stats):
    api = _FakeAPI(stats)
    return {"mlb_stats_api": api,
            "mlb_team_resolver": MLBTeamResolver(), "memory": None,
            "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)}}


def _league_avg_stats():
    # ~4.5 runs/game both offense and defense → near league-average run env.
    return {147: {"runs_scored": 360, "runs_allowed": 360, "games_played": 80},
            119: {"runs_scored": 360, "runs_allowed": 360, "games_played": 80}}


def test_threshold_required():
    model = MLBTotalRunsModel()
    pred = model.predict(_market(), {"home_team": "NYY", "away_team": "LAD"},
                         _ctx(_league_avg_stats()))
    assert pred is None


def test_high_scoring_matchup_favors_over():
    # Both potent offenses + weak pitching → high expected total → over likely.
    stats = {147: {"runs_scored": 480, "runs_allowed": 480, "games_played": 80},
             119: {"runs_scored": 480, "runs_allowed": 480, "games_played": 80}}
    model = MLBTotalRunsModel()
    meta = {"home_team": "NYY", "away_team": "LAD", "threshold": 7.5}
    pred = model.predict(_market(), meta, _ctx(stats))
    assert pred.quant_prob > 0.5
    assert pred.features["expected_runs_total"] > 7.5


def test_low_scoring_matchup_favors_under():
    # Anemic offenses + strong pitching → low total → over unlikely.
    stats = {147: {"runs_scored": 240, "runs_allowed": 240, "games_played": 80},
             119: {"runs_scored": 240, "runs_allowed": 240, "games_played": 80}}
    model = MLBTotalRunsModel()
    meta = {"home_team": "NYY", "away_team": "LAD", "threshold": 8.5}
    pred = model.predict(_market(), meta, _ctx(stats))
    assert pred.quant_prob < 0.5


def test_probability_clamped_to_band():
    model = MLBTotalRunsModel()
    meta = {"home_team": "NYY", "away_team": "LAD", "threshold": 0.5}
    pred = model.predict(_market(), meta, _ctx(_league_avg_stats()))
    assert 0.05 <= pred.quant_prob <= 0.95
    assert pred.model_name == "mlb_total_runs_v1"


def test_abstains_on_unresolved_team():
    model = MLBTotalRunsModel()
    meta = {"home_team": "ZZZ", "away_team": "LAD", "threshold": 8.5}
    assert model.predict(_market(), meta, _ctx(_league_avg_stats())) is None
