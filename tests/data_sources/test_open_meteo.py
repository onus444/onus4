"""Open-Meteo source: URL construction, response parsing, caching, health.

No live calls — ``_get_json`` is stubbed so the tests are deterministic and run
offline (the real probe is exercised only by the health-check-with-network path,
which is skipped here).
"""

import types

from data_sources.open_meteo import OpenMeteoSource

_CURRENT_PAYLOAD = {
    "current": {
        "time": "2026-06-15T19:00",
        "temperature_2m": 78.2,
        "wind_speed_10m": 11.4,
        "wind_direction_10m": 180,
        "precipitation": 0.0,
        "relative_humidity_2m": 62,
        "weather_code": 1,
        "is_day": 1,
    }
}

_FORECAST_PAYLOAD = {
    "hourly": {
        "time": ["2026-06-15T18:00", "2026-06-15T19:00", "2026-06-15T20:00"],
        "temperature_2m": [80.0, 78.2, 75.0],
        "wind_speed_10m": [10.0, 11.4, 9.0],
        "wind_direction_10m": [170, 180, 200],
        "precipitation_probability": [10, 15, 40],
        "precipitation": [0.0, 0.0, 0.2],
        "weather_code": [1, 1, 61],
    }
}


def _source(payload):
    src = OpenMeteoSource(config=None)
    calls = {"n": 0, "last_url": None, "last_params": None}

    def fake_get_json(url, params=None, headers=None, timeout=15.0):
        calls["n"] += 1
        calls["last_url"] = url
        calls["last_params"] = params
        return payload

    src._get_json = fake_get_json  # type: ignore[assignment]
    return src, calls


def test_current_url_and_params_constructed():
    src, calls = _source(_CURRENT_PAYLOAD)
    src.get_current_weather(40.83, -73.93)
    assert calls["last_url"] == OpenMeteoSource.base_url
    p = calls["last_params"]
    assert p["latitude"] == 40.83 and p["longitude"] == -73.93
    assert p["temperature_unit"] == "fahrenheit"
    assert p["wind_speed_unit"] == "mph"
    assert "temperature_2m" in p["current"]
    # The current path does not request the hourly block.
    assert "hourly" not in p


def test_current_response_parsed_into_documented_shape():
    src, _ = _source(_CURRENT_PAYLOAD)
    rec = src.get_current_weather(40.83, -73.93)
    assert rec["temperature_f"] == 78.2
    assert rec["wind_speed_mph"] == 11.4
    assert rec["wind_direction_deg"] == 180
    assert rec["humidity_pct"] == 62
    assert rec["weather_description"] == "Mainly clear"
    assert rec["is_day"] is True
    assert rec["record_type"] == "weather_current"


def test_forecast_parsed_and_probability_is_fraction():
    src, calls = _source(_FORECAST_PAYLOAD)
    recs = src.get_forecast(40.83, -73.93, hours_ahead=3)
    assert len(recs) == 3
    assert calls["last_params"]["hourly"]
    # 40% → 0.40 fraction.
    assert recs[2]["precipitation_probability"] == 0.40
    assert recs[2]["weather_description"] == "Slight rain"


def test_game_time_weather_picks_closest_hour():
    src, _ = _source(_FORECAST_PAYLOAD)
    # 19:30 UTC is closest to the 20:00 forecast row? No — closer to 19:00.
    rec = src.get_game_time_weather(40.83, -73.93, "2026-06-15T19:10:00Z")
    assert rec["observed_at"] == "2026-06-15T19:00"


def test_caching_reduces_duplicate_calls_within_ttl():
    src, calls = _source(_CURRENT_PAYLOAD)
    src.get_current_weather(40.83, -73.93)
    src.get_current_weather(40.83, -73.93)
    assert calls["n"] == 1   # second read served from cache


def test_health_check_healthy_on_good_probe():
    src, _ = _source(_CURRENT_PAYLOAD)
    health = src.health_check()
    assert health.healthy
    assert health.name == "open_meteo"


def test_health_check_degrades_not_raises_on_failure():
    src = OpenMeteoSource(config=None)

    def boom(*a, **k):
        raise RuntimeError("network down")

    src._get_json = boom  # type: ignore[assignment]
    health = src.health_check()   # must not raise
    assert not health.healthy
    assert "network down" in health.detail
