"""Normalizer for the pybaseball (FanGraphs) source.

Maps ``PyBaseballSource`` advanced-pitching + park-factor lookups into canonical
shapes. Advanced pitcher stats become a ``PlayerStats`` (FIP/xFIP/SIERA in
``extras``); park factors are a stable lookup table, returned as a plain dict
(there is no per-entity canonical shape for a league-wide table).
"""

from __future__ import annotations

from typing import Optional

from data_normalization.canonical_shapes import CanonicalMeta, PlayerStats


class PyBaseballNormalizer:
    """Wraps ``PyBaseballSource`` and returns canonical shapes."""

    source_name = "pybaseball_source"

    def __init__(self, source) -> None:
        self.source = source

    def get_pitcher_advanced(self, player_name: str,
                             season: int | None = None) -> PlayerStats:
        """A starter's FanGraphs advanced stats as canonical ``PlayerStats``
        (FIP/xFIP/SIERA/K%/BB% in ``extras``)."""
        q = {"player_name": player_name, "season": season}
        if self.source is None:
            return PlayerStats.empty(self.source_name, "disabled",
                                     "pybaseball source not registered", q,
                                     player_name=player_name, season=season)
        if not player_name:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no player name given", q, season=season)
        if not hasattr(self.source, "get_pitcher_advanced"):
            return PlayerStats.empty(self.source_name, "schema_mismatch",
                                     "source lacks get_pitcher_advanced", q,
                                     player_name=player_name, season=season)
        try:
            raw = self.source.get_pitcher_advanced(player_name, season)
        except Exception as exc:  # noqa: BLE001
            return PlayerStats.empty(self.source_name, "source_unavailable",
                                     str(exc)[:200], q, player_name=player_name,
                                     season=season)
        if not isinstance(raw, dict) or not raw:
            return PlayerStats.empty(self.source_name, "entity_not_found",
                                     "no advanced stats returned", q,
                                     player_name=player_name, season=season)
        return PlayerStats(
            player_name=raw.get("player_name", player_name),
            season=raw.get("season", season),
            extras={k: v for k, v in raw.items()
                    if k not in ("player_name", "season")},
            meta=CanonicalMeta.ok(self.source_name, q),
        )

    def get_park_factors(self, season: int | None = None) -> dict:
        """``{stadium_or_team: run_factor}`` passthrough (a league-wide lookup
        table, not a per-entity canonical shape). ``{}`` when unavailable."""
        if self.source is None or not hasattr(self.source, "get_park_factors"):
            return {}
        try:
            return self.source.get_park_factors(season) or {}
        except Exception:  # noqa: BLE001 — park factors are optional
            return {}

    def _meta(self, query: Optional[dict] = None) -> CanonicalMeta:
        return CanonicalMeta.ok(self.source_name, query or {})
