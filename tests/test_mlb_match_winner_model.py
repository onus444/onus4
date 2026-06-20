"""MLB match-winner model: log5 + Pythagorean math, pitcher cap, home field."""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market(mid="KXMLBGAME-26JUN15LADNYM-LAD"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


class _FakeAPI:
    """Fixed team/pitcher stats, no schedule (no probable pitchers)."""

    def __init__(self, team_stats, pitchers=None):
        self._team_stats = team_stats
        self._pitchers = pitchers or {}

    def get_team_season_stats(self, team_id, season=None):
        return self._team_stats.get(team_id)

    def get_pitcher_season_stats(self, player_id, season=None):
        return self._pitchers.get(player_id)

    def get_schedule(self, start_date, end_date=None):
        return []


def _ctx(api, resolver=None, memory=None):
    """Model context with the data-normalization layer wired (Sprint 15): models
    consume canonical shapes via ``context['normalizers']``, never the raw
    source. ``mlb_stats_api`` is kept too (the model still reads the schedule
    through it for probable-pitcher ids)."""
    return {
        "mlb_stats_api": api,
        "mlb_team_resolver": resolver or MLBTeamResolver(),
        "memory": memory,
        "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
    }


# ----------------------------------------------------------- pure math
def test_pythagorean_math():
    # Equal runs scored/allowed → 0.500.
    assert abs(MLBMatchWinnerModel._pythagorean(700, 700) - 0.5) < 1e-9
    # More runs scored than allowed → above 0.5.
    p = MLBMatchWinnerModel._pythagorean(800, 600)
    assert 0.5 < p < 1.0
    # Hand value with exponent 1.83.
    expected = (800 ** 1.83) / ((800 ** 1.83) + (600 ** 1.83))
    assert abs(p - expected) < 1e-9


def test_pythagorean_zero_runs_is_neutral():
    assert MLBMatchWinnerModel._pythagorean(0, 0) == 0.5


def test_log5_math():
    # Against a league-average (0.5) opponent, you keep your own win rate.
    assert abs(MLBMatchWinnerModel._log5(0.6, 0.5) - 0.6) < 1e-9
    # Two equal teams → coin flip.
    assert abs(MLBMatchWinnerModel._log5(0.55, 0.55) - 0.5) < 1e-9
    # Hand value: log5(0.6, 0.4) = 0.36 / 0.52.
    assert abs(MLBMatchWinnerModel._log5(0.6, 0.4) - (0.36 / 0.52)) < 1e-9


# ----------------------------------------------------------- predict
def test_home_field_advantage_applied():
    # Two identical teams with equally-rated starters → log5 0.5, no pitcher
    # edge and no missing-signal shrink; home gets +0.04, away -0.04. Equal
    # starters are supplied so this isolates HFA from the no-pitcher shrink.
    stats = {147: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80}}
    pitchers = {10: {"ERA": 3.50, "FIP": 3.50}, 20: {"ERA": 3.50, "FIP": 3.50}}
    model = MLBMatchWinnerModel()
    ctx = _ctx(_FakeAPI(stats, pitchers))

    base = {"subject_team": "NYY", "opponent_team": "LAD",
            "probable_pitcher_subject_id": 10,
            "probable_pitcher_opponent_id": 20}
    home = model.predict(_market(), {**base, "is_home": True}, ctx)
    away = model.predict(_market(), {**base, "is_home": False}, ctx)
    assert abs(home.quant_prob - 0.54) < 1e-6
    assert abs(away.quant_prob - 0.46) < 1e-6


def test_missing_pitchers_shrinks_probability_toward_half():
    # A clear season-strength favorite with NEITHER starter rated must not be
    # priced at full team-strength: missing the biggest game-level variable
    # pulls the point estimate toward a coin flip (Brier scores the number, not
    # the confidence scalar). The shrink is linear about 0.5, so the two sides
    # stay complementary.
    stats = {147: {"runs_scored": 820, "runs_allowed": 600, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 780, "games_played": 80}}
    model = MLBMatchWinnerModel()
    ctx = _ctx(_FakeAPI(stats))  # no pitchers, no schedule
    meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True}
    pred = model.predict(_market(), meta, ctx)
    assert pred.features["pitcher_adjustment"] is None
    assert pred.features["missing_signal_shrink"] == \
        MLBMatchWinnerModel.NO_PITCHER_PROB_SHRINK
    # Still favored (same direction) but pulled toward 0.5 vs the unshrunk edge.
    unshrunk = 0.5 + (pred.quant_prob - 0.5) / (
        1.0 - MLBMatchWinnerModel.NO_PITCHER_PROB_SHRINK)
    assert 0.5 < pred.quant_prob < unshrunk


def test_pitcher_adjustment_capped():
    stats = {147: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 600, "games_played": 80}}
    # A huge ERA gap would imply a >0.12 shift; the model must cap it.
    pitchers = {10: {"ERA": 1.00}, 20: {"ERA": 9.00}}
    meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": False,
            "probable_pitcher_subject_id": 10,
            "probable_pitcher_opponent_id": 20}
    model = MLBMatchWinnerModel()
    ctx = _ctx(_FakeAPI(stats, pitchers))
    pred = model.predict(_market(), meta, ctx)
    # base 0.5 + capped pitcher +0.12 - home 0.04 = 0.58.
    assert pred.features["pitcher_adjustment"] == 0.12
    assert abs(pred.quant_prob - 0.58) < 1e-6


def test_abstains_on_unresolved_team():
    model = MLBMatchWinnerModel()
    ctx = _ctx(_FakeAPI({}))
    meta = {"subject_team": "ZZZ", "opponent_team": "LAD", "is_home": True}
    assert model.predict(_market(), meta, ctx) is None


def test_abstains_on_missing_runs():
    stats = {147: {"runs_scored": None, "runs_allowed": None,
                   "games_played": 0}}
    model = MLBMatchWinnerModel()
    ctx = _ctx(_FakeAPI(stats))
    meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True}
    assert model.predict(_market(), meta, ctx) is None


def test_strong_favorite_is_not_a_placeholder():
    # A clearly better team at home with its ace should land well above 0.5.
    stats = {147: {"runs_scored": 820, "runs_allowed": 600, "games_played": 80},
             119: {"runs_scored": 600, "runs_allowed": 780, "games_played": 80}}
    pitchers = {10: {"ERA": 2.80}, 20: {"ERA": 4.50}}
    meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True,
            "probable_pitcher_subject_id": 10,
            "probable_pitcher_opponent_id": 20}
    model = MLBMatchWinnerModel()
    ctx = _ctx(_FakeAPI(stats, pitchers))
    pred = model.predict(_market(), meta, ctx)
    assert pred.quant_prob > 0.6
    assert pred.model_name == "mlb_match_winner_v2"
