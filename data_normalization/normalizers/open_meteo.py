"""Normalizer for the Open-Meteo weather source.

Maps ``OpenMeteoSource.get_game_time_weather`` into a canonical
``WeatherSnapshot``.
"""

from __future__ import annotations

from data_normalization.canonical_shapes import CanonicalMeta, WeatherSnapshot


class OpenMeteoNormalizer:
    """Wraps ``OpenMeteoSource`` and returns canonical ``WeatherSnapshot``."""

    source_name = "open_meteo"

    def __init__(self, source) -> None:
        self.source = source

    def get_game_weather(self, lat: float, lng: float,
                         when, is_outdoor: bool = True) -> WeatherSnapshot:
        """Forecast nearest game start as a canonical ``WeatherSnapshot``.
        ``is_outdoor=False`` (dome) yields an explicit non-empty snapshot flagged
        not-relevant rather than a fetch."""
        q = {"lat": lat, "lng": lng, "when": str(when), "is_outdoor": is_outdoor}
        if self.source is None:
            return WeatherSnapshot.empty(self.source_name, "disabled",
                                         "open_meteo source not registered", q)
        if not is_outdoor:
            return WeatherSnapshot(
                is_outdoor_relevant=False, location_lat=lat, location_lng=lng,
                meta=CanonicalMeta.ok(self.source_name, q))
        if not hasattr(self.source, "get_game_time_weather"):
            return WeatherSnapshot.empty(self.source_name, "schema_mismatch",
                                         "source lacks get_game_time_weather", q)
        try:
            raw = self.source.get_game_time_weather(lat, lng, when)
        except Exception as exc:  # noqa: BLE001
            return WeatherSnapshot.empty(self.source_name, "source_unavailable",
                                         str(exc)[:200], q)
        if not isinstance(raw, dict) or not raw:
            return WeatherSnapshot.empty(self.source_name,
                                         "source_returned_empty",
                                         "no forecast hour matched", q)
        return WeatherSnapshot(
            temperature_f=raw.get("temperature_f"),
            wind_speed_mph=raw.get("wind_speed_mph"),
            wind_direction_deg=raw.get("wind_direction_deg"),
            precipitation_probability=raw.get("precipitation_probability"),
            is_outdoor_relevant=True,
            location_lat=lat,
            location_lng=lng,
            forecast_for=raw.get("observed_at"),
            extras={k: v for k, v in raw.items()
                    if k not in ("temperature_f", "wind_speed_mph",
                                 "wind_direction_deg",
                                 "precipitation_probability", "observed_at")},
            meta=CanonicalMeta.ok(self.source_name, q),
        )
