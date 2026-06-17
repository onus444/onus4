"""Park factor enrichment: extreme parks shrink the favorite toward 0.5.

A Coors-Field game (run factor ~115) produces a probability closer to 0.5 than
the same matchup at a league-average park, and a no-pybaseball context degrades
cleanly to the un-shrunk baseline.
"""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from data_normalization.normalizers.open_meteo import OpenMeteoNormalizer
from data_normalization.normalizers.pybaseball import PyBaseballNormalizer
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market():
    return types.SimpleNamespace(market_id="KXMLBGAME-26JUN15NYYCOL-NYY",
                                 venue="paper", yes_bid=None, yes_ask=None)


class _FakeAPI:
    def __init__(self, team_stats):
        self._t = team_stats

    def get_team_season_stats(self, team_id, season=None):
        return self._t.get(team_id)

    def get_pitcher_season_stats(self, pid, season=None):
        return None

    def get_schedule(self, start, end=None):
        return []


class _FakePark:
    """A pybaseball stand-in exposing only park factors (no FIP)."""

    def __init__(self, factors):
        self._f = factors

    def get_park_factors(self, season=None):
        return self._f

    def get_pitcher_advanced(self, name, season=None):
        return None


# NYY strong favorite, COL weak; COL is the home team (Coors) so is_home=False.
_STATS = {
    147: {"runs_scored": 820, "runs_allowed": 600, "games_played": 80},
    115: {"runs_scored": 600, "runs_allowed": 800, "games_played": 80},
}
_META = {"subject_team": "NYY", "opponent_team": "COL", "is_home": False}


def _predict(park_source):
    api = _FakeAPI(_STATS)
    ctx = {"mlb_stats_api": api,
           "mlb_team_resolver": MLBTeamResolver(), "memory": None,
           "pybaseball_source": park_source, "open_meteo": None,
           "normalizers": {
               "mlb_stats_api": MLBStatsAPINormalizer(api),
               "open_meteo": OpenMeteoNormalizer(None),
               "pybaseball_source": PyBaseballNormalizer(park_source),
           }}
    return MLBMatchWinnerModel().predict(_market(), dict(_META), ctx)


def test_coors_shrinks_favorite_toward_half():
    no_park = _predict(None)
    coors = _predict(_FakePark({"COL": 115.0}))
    # The favorite (NYY > 0.5) gets pulled toward 0.5 at Coors.
    assert no_park.quant_prob > 0.5
    assert coors.quant_prob < no_park.quant_prob
    assert coors.features["park_factor"] == 115.0
    assert coors.features["park_shrink"] is not None


def test_average_park_does_not_shrink():
    coors = _predict(_FakePark({"COL": 115.0}))
    neutral = _predict(_FakePark({"COL": 100.0}))
    # A league-average park (100) applies no shrink → closer to the raw favorite.
    assert neutral.quant_prob > coors.quant_prob
    assert neutral.features["park_shrink"] is None     # no shrink at 100
    assert neutral.features["park_factor"] == 100.0


def test_missing_park_source_degrades_cleanly():
    pred = _predict(None)
    assert pred.features["park_factor"] is None
    assert pred.features["park_shrink"] is None
    assert pred.quant_prob > 0.5      # still a real prediction
