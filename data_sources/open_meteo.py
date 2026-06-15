"""Open-Meteo weather data source (https://open-meteo.com).

Generic, niche-agnostic outdoor-conditions feed. NO API key, NO signup: a plain
HTTP GET with lat/lng returns structured JSON forecasts. CC BY 4.0 — attribution
noted in the README. Free for non-commercial use up to ~10k calls/day, which we
stay far under by caching aggressively (forecasts don't move minute-to-minute).

Single responsibility: fetch weather, normalize it into plain dicts, report
health. It contains NO sport-specific or MLB-specific logic — a stadium's
lat/lng is supplied BY THE CALLER (the MLB niche owns its 30 stadium
coordinates in ``niches/mlb/known_teams.py``). Any future outdoor-sport niche
(soccer, NFL) reuses this source unchanged, passing its own venue coordinates.

Query kinds (the base get() path):
    current   — {kind:'current', lat, lng}            → one current-conditions record
    forecast  — {kind:'forecast', lat, lng, hours_ahead} → hourly records

Convenience methods (``get_current_weather`` / ``get_forecast`` /
``get_game_time_weather``) wrap the get() path and unwrap the single dict the
caller actually wants.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

from config import cfg_get
from data_sources.base import DataSource, SourceHealth

log = logging.getLogger(__name__)

# WMO weather interpretation codes → short human description. Coarse on purpose;
# the model only needs the bucket, not every drizzle variant.
_WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing rime fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    56: "Light freezing drizzle", 57: "Dense freezing drizzle",
    61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
    66: "Light freezing rain", 67: "Heavy freezing rain",
    71: "Slight snow", 73: "Moderate snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Slight rain showers", 81: "Moderate rain showers",
    82: "Violent rain showers", 85: "Slight snow showers",
    86: "Heavy snow showers", 95: "Thunderstorm",
    96: "Thunderstorm w/ slight hail", 99: "Thunderstorm w/ heavy hail",
}


def _wmo_text(code) -> str:
    try:
        return _WMO.get(int(code), f"WMO {code}")
    except (TypeError, ValueError):
        return ""


class OpenMeteoSource(DataSource):
    name = "open_meteo"
    description = (
        "Open-Meteo weather (free, no key). Query: {kind:'current', lat, lng} "
        "for current conditions or {kind:'forecast', lat, lng, hours_ahead:int} "
        "for the hourly forecast. Returns temperature_f, wind_speed_mph, "
        "wind_direction_deg, precipitation_probability, humidity_pct, "
        "weather_description. Generic — pass any outdoor venue's coordinates."
    )
    # Polite spacing; the quota is generous and everything is cached anyway.
    min_request_interval = 1.0
    cache_ttl = 1800.0   # 30 min — forecasts barely move
    base_url = "https://api.open-meteo.com/v1/forecast"

    _CURRENT_FIELDS = ("temperature_2m,wind_speed_10m,wind_direction_10m,"
                       "precipitation,relative_humidity_2m,weather_code,is_day")
    _HOURLY_FIELDS = ("temperature_2m,wind_speed_10m,wind_direction_10m,"
                      "precipitation_probability,precipitation,weather_code")

    def __init__(self, config=None) -> None:
        super().__init__()
        self.config = config
        self._ttl = cfg_get(config, "open_meteo_cache_seconds", 1800)

    def cache_ttl_for(self, query: dict) -> float:
        return self._ttl

    # ------------------------------------------------------- DataSource ABC
    def fetch(self, query: dict) -> Any:
        lat, lng = query.get("lat"), query.get("lng")
        if lat is None or lng is None:
            raise ValueError("open_meteo query requires 'lat' and 'lng'")
        kind = query.get("kind", "current")
        params = {
            "latitude": lat,
            "longitude": lng,
            "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph",
            "precipitation_unit": "mm",
            "timezone": "auto",
            "forecast_days": 2,
        }
        if kind == "forecast":
            params["hourly"] = self._HOURLY_FIELDS
        else:
            params["current"] = self._CURRENT_FIELDS
        data = self._get_json(self.base_url, params=params)
        return {"kind": kind, "data": data}

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict):
            return []
        kind = raw.get("kind", "current")
        data = raw.get("data", {}) or {}
        if kind == "forecast":
            return self._normalize_hourly(data)
        rec = self._normalize_current(data)
        return [rec] if rec else []

    @staticmethod
    def _normalize_current(data: dict) -> dict | None:
        cur = data.get("current")
        if not isinstance(cur, dict):
            return None
        code = cur.get("weather_code")
        return {
            "source": "open_meteo",
            "record_type": "weather_current",
            "temperature_f": cur.get("temperature_2m"),
            "wind_speed_mph": cur.get("wind_speed_10m"),
            "wind_direction_deg": cur.get("wind_direction_10m"),
            "precipitation_mm": cur.get("precipitation"),
            "precipitation_probability": None,   # not in the current block
            "humidity_pct": cur.get("relative_humidity_2m"),
            "weather_code": code,
            "weather_description": _wmo_text(code),
            "is_day": bool(cur.get("is_day")),
            "observed_at": cur.get("time"),
            "fetched_at": time.time(),
        }

    @staticmethod
    def _normalize_hourly(data: dict) -> list[dict]:
        hourly = data.get("hourly")
        if not isinstance(hourly, dict):
            return []
        times = hourly.get("time") or []
        out: list[dict] = []
        for i, t in enumerate(times):
            def at(key):
                seq = hourly.get(key) or []
                return seq[i] if i < len(seq) else None
            code = at("weather_code")
            out.append({
                "source": "open_meteo",
                "record_type": "weather_hourly",
                "temperature_f": at("temperature_2m"),
                "wind_speed_mph": at("wind_speed_10m"),
                "wind_direction_deg": at("wind_direction_10m"),
                "precipitation_mm": at("precipitation"),
                "precipitation_probability": _as_fraction(
                    at("precipitation_probability")),
                "humidity_pct": None,   # not requested on the hourly block
                "weather_code": code,
                "weather_description": _wmo_text(code),
                "is_day": None,
                "observed_at": t,
                "fetched_at": time.time(),
            })
        return out

    # ------------------------------------------------ convenience methods
    def get_current_weather(self, lat: float, lng: float) -> Optional[dict]:
        """Current conditions at a location, or None on any failure."""
        try:
            recs = self.get({"kind": "current", "lat": lat, "lng": lng})
        except Exception as exc:  # noqa: BLE001 — weather is an optional feature
            log.info("open_meteo: current weather (%s,%s) failed: %s",
                     lat, lng, exc)
            return None
        return recs[0] if recs else None

    def get_forecast(self, lat: float, lng: float,
                     hours_ahead: int = 24) -> list[dict]:
        """Hourly forecast for the next ``hours_ahead`` hours (best-effort).
        Returns [] on failure."""
        try:
            recs = self.get({"kind": "forecast", "lat": lat, "lng": lng,
                             "hours_ahead": hours_ahead})
        except Exception as exc:  # noqa: BLE001
            log.info("open_meteo: forecast (%s,%s) failed: %s", lat, lng, exc)
            return []
        return recs[: max(0, int(hours_ahead))] if hours_ahead else recs

    def get_game_time_weather(self, lat: float, lng: float,
                              game_datetime) -> Optional[dict]:
        """The forecast hour closest to game start. ``game_datetime`` may be a
        datetime or an ISO-8601 string (with or without a trailing 'Z'). None
        when the forecast is unavailable or the time can't be parsed."""
        target = _parse_dt(game_datetime)
        if target is None:
            return None
        forecast = self.get_forecast(lat, lng, hours_ahead=48)
        if not forecast:
            return None
        best, best_gap = None, None
        for rec in forecast:
            obs = _parse_dt(rec.get("observed_at"))
            if obs is None:
                continue
            gap = abs((obs - target).total_seconds())
            if best_gap is None or gap < best_gap:
                best, best_gap = rec, gap
        return best

    # -------------------------------------------------------------- health
    def health_check(self) -> SourceHealth:
        """Tiny single-location probe (NYC). Never raises — an unreachable API
        degrades the source so dependent niches drop the weather feature rather
        than crashing."""
        start = time.time()
        try:
            recs = self.get({"kind": "current", "lat": 40.7128, "lng": -74.0060})
            ms = (time.time() - start) * 1000
            if not recs:
                return SourceHealth(self.name, False, ms,
                                    detail="empty current-weather payload")
            return SourceHealth(self.name, True, ms,
                                detail=f"current temp {recs[0].get('temperature_f')}°F",
                                last_success_at=time.time())
        except Exception as exc:  # noqa: BLE001 — health checks must not raise
            ms = (time.time() - start) * 1000
            return SourceHealth(self.name, False, ms, detail=str(exc)[:200])

    def health_query(self) -> dict:
        return {"kind": "current", "lat": 40.7128, "lng": -74.0060}


def _as_fraction(pct) -> Optional[float]:
    """Open-Meteo reports precipitation_probability as a 0-100 percent; we
    surface a 0-1 fraction to match the documented return shape."""
    if pct is None:
        return None
    try:
        return round(float(pct) / 100.0, 4)
    except (TypeError, ValueError):
        return None


def _parse_dt(value) -> Optional[datetime]:
    """Parse a datetime or ISO-8601 string to an aware datetime (UTC when the
    string carries no offset). None on failure."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
