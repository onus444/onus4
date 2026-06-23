"""Game-time weather → a home-run/offense multiplier for outdoor parks.

Single responsibility: turn the forecast at a stadium's coordinates into a simple,
well-grounded HR factor — warm air carries the ball, cold air kills it. Domes and
unresolved parks return None (neutral). It reads coordinates from the static park
table and the forecast from Open-Meteo; it holds no model math beyond the
temperature→carry relationship, and never raises.

Wind is deliberately NOT used as a directional factor: without each park's field
orientation, wind direction is ambiguous, and a wrong-signed wind term is worse
than none. Temperature is the robust, orientation-independent signal.
"""

from __future__ import annotations

import logging

from niches.mlb.park_factors import park_coords

log = logging.getLogger(__name__)

_BASELINE_F = 70.0       # neutral temperature
_PER_DEGREE = 0.006      # ~0.6% HR per °F off baseline (carry effect)
_FLOOR, _CEIL = 0.92, 1.10


def weather_hr_factor(game: dict, context: dict) -> float | None:
    """HR multiplier from the forecast at this game's park, or None for a dome /
    unresolved park / missing forecast (caller treats None as neutral 1.0)."""
    meteo = (context or {}).get("open_meteo")
    if meteo is None:
        return None
    coords = park_coords(game.get("home_team"), game.get("venue"))
    if coords is None:                      # dome or unknown park → neutral
        return None
    lat, lng = coords
    temp = _game_time_temp(meteo, lat, lng, game.get("game_datetime"))
    if temp is None:
        return None
    factor = 1.0 + (float(temp) - _BASELINE_F) * _PER_DEGREE
    return round(max(_FLOOR, min(_CEIL, factor)), 3)


def _game_time_temp(meteo, lat, lng, game_dt) -> float | None:
    try:
        if game_dt and hasattr(meteo, "get_game_time_weather"):
            wx = meteo.get_game_time_weather(lat, lng, game_dt)
        else:
            wx = meteo.get_current_weather(lat, lng)
    except Exception:  # noqa: BLE001 — weather is best-effort
        log.info("mlb weather: forecast fetch failed for %.3f,%.3f", lat, lng)
        return None
    if not wx:
        return None
    temp = wx.get("temperature_f")
    if temp is None:
        temp = wx.get("temperature")
    try:
        return float(temp) if temp is not None else None
    except (TypeError, ValueError):
        return None
