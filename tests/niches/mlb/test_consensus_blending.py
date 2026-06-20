"""Consensus blending: the bookmaker prior nudges the quant, degrades cleanly."""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.consensus import GameConsensus
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.models.total_runs import MLBTotalRunsModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market(mid="KXMLBGAME-26JUN15LADNYM-LAD"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


class _FakeAPI:
    def __init__(self, team_stats, pitchers=None):
        self._team_stats = team_stats
        self._pitchers = pitchers or {}

    def get_team_season_stats(self, team_id, season=None):
        return self._team_stats.get(team_id)

    def get_pitcher_season_stats(self, player_id, season=None):
        return self._pitchers.get(player_id)

    def get_schedule(self, start_date, end_date=None):
        return []


class _FakeConsensus:
    """Returns a fixed subject-oriented consensus regardless of orientation."""

    def __init__(self, gc):
        self._gc = gc

    def for_game(self, subject_id, opponent_id, subject_is_home):
        return self._gc


def _ctx(api, consensus=None, weight=0.4):
    return {
        "mlb_stats_api": api,
        "mlb_team_resolver": MLBTeamResolver(),
        "memory": None,
        "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
        "mlb_consensus": consensus,
        "mlb_consensus_blend_weight": weight,
    }


def test_match_winner_blends_toward_consensus():
    # Even teams + equal aces → quant ~0.54 at home. A consensus of 0.80 for the
    # subject should pull the blended probability up, between the two.
    stats = {147: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80}}
    pitchers = {10: {"ERA": 3.5, "FIP": 3.5}, 20: {"ERA": 3.5, "FIP": 3.5}}
    meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True,
            "probable_pitcher_subject_id": 10,
            "probable_pitcher_opponent_id": 20}
    model = MLBMatchWinnerModel()

    quant_only = model.predict(_market(), meta, _ctx(_FakeAPI(stats, pitchers),
                                                     consensus=None))
    gc = GameConsensus(prob_subject=0.80, books=5)
    blended = model.predict(_market(), meta,
                            _ctx(_FakeAPI(stats, pitchers),
                                 consensus=_FakeConsensus(gc)))
    assert quant_only.quant_prob < blended.quant_prob < 0.80
    assert blended.features["consensus_prob_subject"] == 0.80
    assert blended.features["consensus_books"] == 5
    # Books >= 3 ⇒ weight reaches the configured ceiling.
    assert blended.features["consensus_weight"] == 0.4


def test_match_winner_zero_weight_disables_blend():
    stats = {147: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80}}
    pitchers = {10: {"ERA": 3.5, "FIP": 3.5}, 20: {"ERA": 3.5, "FIP": 3.5}}
    meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True,
            "probable_pitcher_subject_id": 10,
            "probable_pitcher_opponent_id": 20}
    gc = GameConsensus(prob_subject=0.80, books=5)
    pred = MLBMatchWinnerModel().predict(
        _market(), meta, _ctx(_FakeAPI(stats, pitchers),
                              consensus=_FakeConsensus(gc), weight=0.0))
    assert pred.features["consensus_weight"] is None


def test_total_runs_blends_only_on_matching_line():
    stats = {147: {"runs_scored": 400, "runs_allowed": 400, "games_played": 80},
             119: {"runs_scored": 400, "runs_allowed": 400, "games_played": 80}}
    meta = {"home_team": "NYY", "away_team": "LAD", "threshold": 8.5}
    model = MLBTotalRunsModel()
    mkt = _market("KXMLBTOTALRUNS-26JUN15LADNYM-8.5")

    # Matching line (8.5) → blends.
    gc = GameConsensus(prob_over=0.65, total_point=8.5, books=4)
    blended = model.predict(mkt, meta, _ctx(_FakeAPI(stats),
                                            consensus=_FakeConsensus(gc)))
    assert blended.features["consensus_prob_over"] == 0.65
    assert blended.features["consensus_total_line"] == 8.5

    # Mismatched line (9.5 vs 8.5) → skipped, no consensus applied.
    gc2 = GameConsensus(prob_over=0.65, total_point=9.5, books=4)
    skipped = model.predict(mkt, meta, _ctx(_FakeAPI(stats),
                                            consensus=_FakeConsensus(gc2)))
    assert skipped.features["consensus_prob_over"] is None
