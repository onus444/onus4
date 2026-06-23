"""Static park factors (never-blocks) and the weather HR multiplier."""

import types

from niches.mlb.park_factors import (normalize_park_factor, park_coords,
                                      park_hr_factor)
from niches.mlb.weather import weather_hr_factor


def test_park_factor_by_team_and_venue():
    assert park_hr_factor("Colorado Rockies") == 1.18      # Coors mile-high
    assert park_hr_factor("San Francisco Giants") == 0.90  # Oracle suppresses
    # Venue-only resolution works too.
    assert park_hr_factor(None, "Coors Field") == 1.18
    # Unknown park → None so the caller keeps its own fallback.
    assert park_hr_factor("Nowhere FC") is None


def test_normalize_accepts_both_scales():
    assert normalize_park_factor(112) == 1.12       # ~100-scaled live feed
    assert normalize_park_factor(1.12) == 1.12      # ~1.0-scaled static
    assert normalize_park_factor(None) == 1.0
    assert normalize_park_factor(999) == 1.4        # clamped


def test_park_coords_none_for_dome():
    assert park_coords("Toronto Blue Jays") is None        # retractable dome
    assert park_coords("Colorado Rockies") is not None      # outdoor


def test_weather_warm_boosts_cold_suppresses():
    warm = types.SimpleNamespace(
        get_current_weather=lambda lat, lng: {"temperature_f": 95})
    cold = types.SimpleNamespace(
        get_current_weather=lambda lat, lng: {"temperature_f": 45})
    game = {"home_team": "Colorado Rockies", "venue": "Coors Field"}
    assert weather_hr_factor(game, {"open_meteo": warm}) > 1.0
    assert weather_hr_factor(game, {"open_meteo": cold}) < 1.0


def test_weather_neutral_for_dome():
    src = types.SimpleNamespace(
        get_current_weather=lambda lat, lng: {"temperature_f": 95})
    game = {"home_team": "Toronto Blue Jays", "venue": "Rogers Centre"}
    assert weather_hr_factor(game, {"open_meteo": src}) is None   # dome → neutral
