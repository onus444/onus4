"""Weather enrichment: wind blowing out gives the better offense a small boost.

Outdoor stadium only; a no-open_meteo context (or a dome) degrades cleanly to
the baseline with no weather adjustment.
"""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from data_normalization.normalizers.open_meteo import OpenMeteoNormalizer
from data_normalization.normalizers.pybaseball import PyBaseballNormalizer
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.team_resolver import MLBTeamResolver


def _market():
    return types.SimpleNamespace(market_id="KXMLBGAME-26JUN15CWSNYY-NYY",
                                 venue="paper", yes_bid=None, yes_ask=None)


class _FakeAPI:
    def get_team_season_stats(self, team_id, season=None):
        return _STATS.get(team_id)

    def get_pitcher_season_stats(self, pid, season=None):
        return None

    def get_schedule(self, start, end=None):
        return []


class _FakeWeather:
    def __init__(self, weather):
        self._w = weather
        self.calls = 0

    def get_game_time_weather(self, lat, lng, when):
        self.calls += 1
        return self._w


# NYY (home, id 147 — outdoor Yankee Stadium) is the better offense.
_STATS = {
    147: {"runs_scored": 760, "runs_allowed": 640, "games_played": 80},
    145: {"runs_scored": 600, "runs_allowed": 720, "games_played": 80},
}
_META = {"subject_team": "NYY", "opponent_team": "CWS", "is_home": True,
         "game_datetime": "2026-06-15T23:05:00Z"}

_WIND_OUT = {"temperature_f": 72.0, "wind_speed_mph": 14.0,
             "wind_direction_deg": 180, "precipitation_probability": 0.10,
             "weather_description": "Mainly clear", "observed_at": "x"}


def _predict(weather_source):
    api = _FakeAPI()
    ctx = {"mlb_stats_api": api, "mlb_team_resolver": MLBTeamResolver(),
           "memory": None, "pybaseball_source": None,
           "open_meteo": weather_source,
           "normalizers": {
               "mlb_stats_api": MLBStatsAPINormalizer(api),
               "open_meteo": OpenMeteoNormalizer(weather_source),
               "pybaseball_source": PyBaseballNormalizer(None),
           }}
    return MLBMatchWinnerModel().predict(_market(), dict(_META), ctx)


def test_wind_out_boosts_the_better_offense():
    fake = _FakeWeather(_WIND_OUT)
    baseline = _predict(None)
    windy = _predict(fake)
    assert fake.calls == 1                       # weather source was consulted
    assert windy.quant_prob > baseline.quant_prob
    adj = windy.features["weather_adjustment"]
    assert adj is not None and adj > 0
    assert windy.features["weather"]["wind_blowing_out"] is True


def test_rain_likely_reduces_confidence():
    rainy = dict(_WIND_OUT, precipitation_probability=0.70)
    dry = _predict(_FakeWeather(_WIND_OUT))
    wet = _predict(_FakeWeather(rainy))
    assert wet.features["weather"]["rain_likely"] is True
    assert wet.confidence < dry.confidence


def test_no_weather_source_degrades_cleanly():
    pred = _predict(None)
    assert pred.features["weather_adjustment"] is None
    assert pred.features["weather"] is None


def test_dome_skips_weather_lookup():
    # Toronto (Rogers Centre) is flagged is_dome — the weather source must not
    # even be called, and no weather adjustment is applied.
    fake = _FakeWeather(_WIND_OUT)
    meta = {"subject_team": "TOR", "opponent_team": "NYY", "is_home": True,
            "game_datetime": "2026-06-15T23:05:00Z"}
    stats = {141: {"runs_scored": 700, "runs_allowed": 680, "games_played": 80},
             147: {"runs_scored": 760, "runs_allowed": 640, "games_played": 80}}

    class _API:
        def get_team_season_stats(self, tid, season=None):
            return stats.get(tid)

        def get_pitcher_season_stats(self, pid, season=None):
            return None

        def get_schedule(self, s, e=None):
            return []

    api = _API()
    ctx = {"mlb_stats_api": api, "mlb_team_resolver": MLBTeamResolver(),
           "memory": None, "pybaseball_source": None, "open_meteo": fake,
           "normalizers": {
               "mlb_stats_api": MLBStatsAPINormalizer(api),
               "open_meteo": OpenMeteoNormalizer(fake),
               "pybaseball_source": PyBaseballNormalizer(None),
           }}
    pred = MLBMatchWinnerModel().predict(_market(), meta, ctx)
    assert fake.calls == 0
    assert pred.features["weather"] is None
