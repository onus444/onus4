"""FIP now comes from the official MLB Stats API (computed from its raw
components, keyed by player_id) instead of scraping FanGraphs. The model prefers
that FIP gap over ERA, and the source computes FIP correctly from a stat block.
"""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from data_sources import mlb_stats_api as mod
from data_sources.mlb_stats_api import (MLBStatsAPISource, _compute_fip,
                                        _innings_to_float)
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.team_resolver import MLBTeamResolver


# --------------------------------------------------------------- pure helpers
def test_innings_thirds_notation():
    assert _innings_to_float("90.0") == 90.0
    assert round(_innings_to_float("90.1"), 3) == round(90 + 1 / 3, 3)
    assert round(_innings_to_float("90.2"), 3) == round(90 + 2 / 3, 3)
    assert _innings_to_float(None) is None
    assert _innings_to_float("-") is None


def test_compute_fip_formula_and_missing_components():
    # (13*10 + 3*(30+5) - 2*100)/90 + 3.10
    expected = round((13 * 10 + 3 * (30 + 5) - 2 * 100) / 90.0 + 3.10, 2)
    assert _compute_fip(10, 30, 5, 100, 90.0, 3.10) == expected
    # HBP defaults to 0 when absent.
    assert _compute_fip(10, 30, None, 100, 90.0, 3.10) == \
        round((13 * 10 + 3 * 30 - 2 * 100) / 90.0 + 3.10, 2)
    # A missing core component or zero innings → None (no guessing).
    assert _compute_fip(None, 30, 5, 100, 90.0, 3.10) is None
    assert _compute_fip(10, 30, 5, 100, 0, 3.10) is None


# --------------------------------------------------------------- source compute
def test_source_computes_fip_from_stat_block(monkeypatch):
    block = {"stats": [{"stat": {
        "era": "3.50", "whip": "1.10", "inningsPitched": "90.1",
        "strikeOuts": "100", "baseOnBalls": "30", "homeRuns": "10",
        "hitByPitch": "5"}}]}

    class _FakeStatsapi:
        def player_stat_data(self, pid, group, type):  # noqa: A002 — lib's kwarg
            return block

    monkeypatch.setattr(mod, "statsapi", _FakeStatsapi())
    out = MLBStatsAPISource().get_pitcher_season_stats(123)
    ip = 90 + 1 / 3
    assert out["FIP"] == round((13 * 10 + 3 * (30 + 5) - 2 * 100) / ip + 3.10, 2)
    assert out["ERA"] == 3.50


# --------------------------------------------------------------- model wiring
def _market(mid="KXMLBGAME-26JUN15LADNYY-NYY"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


class _FakeAPI:
    def __init__(self, team_stats, pitcher_stats):
        self._t = team_stats
        self._p = pitcher_stats

    def get_team_season_stats(self, team_id, season=None):
        return self._t.get(team_id)

    def get_pitcher_season_stats(self, pid, season=None):
        return self._p.get(pid)

    def get_schedule(self, start, end=None):
        return []


def _ctx(api):
    return {"mlb_stats_api": api, "mlb_team_resolver": MLBTeamResolver(),
            "memory": None,
            "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
            "data_sources_consulted": []}


_TEAMS = {147: {"runs_scored": 700, "runs_allowed": 650, "games_played": 80},
          119: {"runs_scored": 690, "runs_allowed": 660, "games_played": 80}}
_META = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True,
         "probable_pitcher_subject_id": 1, "probable_pitcher_opponent_id": 2,
         "probable_pitcher_subject": "Ace A", "probable_pitcher_opponent": "Ace B"}


def test_model_prefers_official_fip_over_era():
    # Subject's starter is far better (lower FIP) → positive pitcher adjustment.
    pitchers = {1: {"player_id": 1, "ERA": 4.0, "FIP": 3.0, "IP": 100},
                2: {"player_id": 2, "ERA": 3.9, "FIP": 4.5, "IP": 100}}
    ctx = _ctx(_FakeAPI(_TEAMS, pitchers))
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), ctx)
    assert pred is not None
    assert pred.features["pitcher_stat"] == "FIP"
    assert pred.features["pitcher_adjustment"] > 0     # subject's FIP edge helps


def test_model_falls_back_to_era_when_fip_absent():
    pitchers = {1: {"player_id": 1, "ERA": 3.0, "FIP": None, "IP": 100},
                2: {"player_id": 2, "ERA": 4.5, "FIP": None, "IP": 100}}
    ctx = _ctx(_FakeAPI(_TEAMS, pitchers))
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), ctx)
    assert pred is not None
    assert pred.features["pitcher_stat"] == "ERA"
    assert pred.features["pitcher_adjustment"] > 0


def test_model_rates_one_starter_against_league_when_opponent_missing():
    # Only the subject's ace resolves; the opponent's starter is unknown. The
    # model must still produce a (reduced-weight) adjustment vs league average
    # rather than null — the old behavior dropped the whole signal.
    pitchers = {1: {"player_id": 1, "ERA": 4.0, "FIP": 2.8, "IP": 100}}
    ctx = _ctx(_FakeAPI(_TEAMS, pitchers))
    pred = MLBMatchWinnerModel().predict(_market(), dict(_META), ctx)
    assert pred is not None
    assert pred.features["pitcher_stat"] == "FIP*"        # one-sided marker
    assert pred.features["pitcher_adjustment"] is not None
    assert pred.features["pitcher_adjustment"] > 0        # ace below league FIP


def test_missing_pitchers_discounts_confidence():
    """An enrichment-starved game (no pitcher read) reports lower confidence than
    the same matchup with both starters known — confidence must be honest."""
    full = {1: {"player_id": 1, "ERA": 4.0, "FIP": 3.0, "IP": 100},
            2: {"player_id": 2, "ERA": 3.9, "FIP": 3.1, "IP": 100}}
    none = {}  # neither starter resolves
    p_full = MLBMatchWinnerModel().predict(_market(), dict(_META),
                                           _ctx(_FakeAPI(_TEAMS, full)))
    p_none = MLBMatchWinnerModel().predict(_market(), dict(_META),
                                           _ctx(_FakeAPI(_TEAMS, none)))
    assert p_none.features["pitcher_adjustment"] is None
    assert p_none.confidence < p_full.confidence


def test_one_sided_adjustment_is_smaller_than_two_sided():
    """A one-sided read is down-weighted vs the same gap measured two-sided."""
    two_sided = {1: {"player_id": 1, "ERA": 4.0, "FIP": 2.8, "IP": 100},
                 2: {"player_id": 2, "ERA": 4.0, "FIP": 4.1, "IP": 100}}
    one_sided = {1: {"player_id": 1, "ERA": 4.0, "FIP": 2.8, "IP": 100}}
    p2 = MLBMatchWinnerModel().predict(_market(), dict(_META),
                                       _ctx(_FakeAPI(_TEAMS, two_sided)))
    p1 = MLBMatchWinnerModel().predict(_market(), dict(_META),
                                       _ctx(_FakeAPI(_TEAMS, one_sided)))
    # Same subject FIP (2.8) vs league 4.1 ≈ opponent 4.1, but one-sided is
    # weighted down, so its adjustment magnitude is strictly smaller.
    assert abs(p1.features["pitcher_adjustment"]) < abs(
        p2.features["pitcher_adjustment"])
