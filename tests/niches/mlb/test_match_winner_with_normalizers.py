"""The MLB match-winner model consumes canonical TeamStats via the normalizer
layer: it abstains with a structured reason on empty data and records provenance
into the context bucket on the happy path (Sprint 15)."""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market(mid="KXMLBGAME-26JUN15LADNYY-NYY"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


class _FakeAPI:
    def __init__(self, team_stats):
        self._t = team_stats

    def get_team_season_stats(self, team_id, season=None):
        return self._t.get(team_id)

    def get_pitcher_season_stats(self, pid, season=None):
        return None

    def get_schedule(self, start, end=None):
        return []


def _ctx(api):
    return {"mlb_stats_api": api, "mlb_team_resolver": MLBTeamResolver(),
            "memory": None,
            "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
            "data_sources_consulted": []}


_META = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True}


def test_abstains_with_reason_on_season_no_data_yet():
    # Both teams report a started-but-empty season (the exact 2026 bug shape).
    stats = {147: {"runs_scored": None, "runs_allowed": None, "games_played": 0},
             119: {"runs_scored": None, "runs_allowed": None, "games_played": 0}}
    ctx = _ctx(_FakeAPI(stats))
    assert MLBMatchWinnerModel().predict(_market(), dict(_META), ctx) is None
    # The empty consult is still recorded (provenance even on abstain).
    reasons = [m["empty_reason"] for m in ctx["data_sources_consulted"]]
    assert "season_no_data_yet" in reasons


def test_happy_path_predicts_and_records_provenance():
    stats = {147: {"runs_scored": 760, "runs_allowed": 640, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 720, "games_played": 80}}
    ctx = _ctx(_FakeAPI(stats))
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), ctx)
    assert pred is not None and pred.quant_prob > 0.5
    # Two team consults recorded, both non-empty, from mlb_stats_api.
    consulted = ctx["data_sources_consulted"]
    assert len(consulted) >= 2
    assert all(m["source"] == "mlb_stats_api" for m in consulted[:2])
    assert all(m["is_empty"] is False for m in consulted[:2])
