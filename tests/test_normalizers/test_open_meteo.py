"""Open-Meteo normalizer: forecast → WeatherSnapshot; dome short-circuits without
a fetch; missing source / no forecast get structured reasons."""

from data_normalization.normalizers.open_meteo import OpenMeteoNormalizer


class _FakeMeteo:
    def __init__(self, weather):
        self._w = weather
        self.calls = 0

    def get_game_time_weather(self, lat, lng, when):
        self.calls += 1
        return self._w


def test_disabled_when_source_missing():
    snap = OpenMeteoNormalizer(None).get_game_weather(40.0, -73.0, "x")
    assert snap.meta.is_empty and snap.meta.empty_reason == "disabled"


def test_dome_does_not_fetch():
    fake = _FakeMeteo({"temperature_f": 70})
    snap = OpenMeteoNormalizer(fake).get_game_weather(40.0, -73.0, "x",
                                                      is_outdoor=False)
    assert fake.calls == 0
    assert snap.is_outdoor_relevant is False
    assert snap.meta.is_empty is False


def test_no_forecast_is_source_returned_empty():
    snap = OpenMeteoNormalizer(_FakeMeteo(None)).get_game_weather(40.0, -73.0, "x")
    assert snap.meta.is_empty and snap.meta.empty_reason == "source_returned_empty"


def test_populated():
    fake = _FakeMeteo({"temperature_f": 68.0, "wind_speed_mph": 12.0,
                       "wind_direction_deg": 180,
                       "precipitation_probability": 0.1,
                       "observed_at": "2026-06-15T23:00:00Z",
                       "weather_description": "Mainly clear"})
    snap = OpenMeteoNormalizer(fake).get_game_weather(40.0, -73.0, "x")
    assert fake.calls == 1
    assert not snap.meta.is_empty
    assert snap.temperature_f == 68.0 and snap.wind_speed_mph == 12.0
    assert snap.forecast_for == "2026-06-15T23:00:00Z"
    assert snap.extras["weather_description"] == "Mainly clear"
