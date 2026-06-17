"""Canonical data shapes consumed by niche models.

Each canonical shape is a dataclass with two parts:
1. The data fields (typed, optional where appropriate, sport-agnostic at the
   top level; sport-specific fields live in ``extras``).
2. A ``CanonicalMeta`` block tracking provenance (which source, when, what we
   asked for) and the empty/error reason.

A niche model NEVER receives ``None`` or an empty dict — it receives a shape
with ``meta.is_empty=True`` and a structured ``meta.empty_reason``, OR a
populated shape with ``meta.is_empty=False``. The model decides what to do based
on which. To guarantee ``meta`` is never ``None`` (the reference design left it
defaulting to ``None``, which would crash the convenience methods), every shape
is built through the ``CanonicalMeta`` factories and the ``*.empty(...)``
classmethods below.

This module imports nothing from ``data_sources`` or ``niches`` — it is the
shared vocabulary both ends agree on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

# The closed set of reasons a canonical shape can be empty. "ok" means data is
# present. Everything else is a documented, distinguishable failure mode so a
# niche (and the auditor) can tell "the source is down" from "the season hasn't
# started" from "we asked for a team that doesn't exist".
EmptyReason = Literal[
    "ok",                       # data is present, not empty
    "source_unavailable",       # source raised / timed out / 5xx
    "source_returned_empty",    # source returned a response but no payload
    "entity_not_found",         # team/player/etc. doesn't exist in the source
    "season_not_started",       # query was for a future season
    "season_no_data_yet",       # current season but no games played yet
    "schema_mismatch",          # source returned an unexpected shape
    "parse_error",              # we couldn't parse the response
    "auth_required",            # source needs auth we don't have
    "rate_limited",             # source returned 429
    "disabled",                 # this source is disabled in config / absent
]


def _now_iso() -> str:
    """UTC ISO-8601 timestamp (``YYYY-MM-DDTHH:MM:SSZ``) — the same format the
    store/dashboard layer uses, so canonical timestamps interleave cleanly."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_consulted(context: dict, *metas: "CanonicalMeta") -> None:
    """Append canonical-meta provenance to ``context['data_sources_consulted']``
    when the niche has seeded that list.

    A niche-agnostic side-channel: a model calls this as it consults each
    normalizer, recording WHICH source it touched and whether that source had
    data (``meta.empty_reason``). The decision layer later persists the list so
    the auditor can spot data-source degradation. A no-op when the bucket is
    absent (unit tests, ad-hoc calls), so models can call it unconditionally.
    """
    if not isinstance(context, dict):
        return
    bucket = context.get("data_sources_consulted")
    if isinstance(bucket, list):
        for meta in metas:
            if meta is not None:
                bucket.append(meta.as_dict())


@dataclass
class CanonicalMeta:
    """Provenance + state metadata that travels with every canonical shape."""

    source_name: str                 # e.g. "mlb_stats_api"
    fetched_at: str                  # ISO timestamp
    is_empty: bool
    empty_reason: EmptyReason
    empty_detail: str = ""           # optional extra detail when empty
    cache_hit: bool = False
    raw_query: dict = field(default_factory=dict)  # what we asked for

    @classmethod
    def ok(cls, source_name: str, raw_query: Optional[dict] = None,
           cache_hit: bool = False) -> "CanonicalMeta":
        """Meta for a populated (non-empty) shape."""
        return cls(source_name=source_name, fetched_at=_now_iso(),
                   is_empty=False, empty_reason="ok", cache_hit=cache_hit,
                   raw_query=raw_query or {})

    @classmethod
    def empty(cls, source_name: str, reason: EmptyReason, detail: str = "",
              raw_query: Optional[dict] = None) -> "CanonicalMeta":
        """Meta for an empty shape, carrying the structured reason + detail."""
        return cls(source_name=source_name, fetched_at=_now_iso(),
                   is_empty=True, empty_reason=reason, empty_detail=detail or "",
                   raw_query=raw_query or {})

    def as_dict(self) -> dict:
        """JSON-safe view (for AI tool results, decision provenance, auditing)."""
        return {
            "source": self.source_name,
            "fetched_at": self.fetched_at,
            "is_empty": self.is_empty,
            "empty_reason": self.empty_reason,
            "empty_detail": self.empty_detail,
            "cache_hit": self.cache_hit,
        }


@dataclass
class TeamStats:
    """Canonical team-level statistics for a season.

    Sport-agnostic by design — fields that don't apply to a sport are ``None``.
    Sport-specific numbers (OPS, ERA, map win rate, ...) live in ``extras``.
    """

    team_id: Optional[str] = None       # source-specific id, kept verbatim
    team_name: Optional[str] = None
    season: Optional[int] = None
    games_played: Optional[int] = None
    wins: Optional[int] = None
    losses: Optional[int] = None
    draws: Optional[int] = None         # for sports with draws
    win_pct: Optional[float] = None
    points_scored: Optional[float] = None    # runs, goals, points
    points_allowed: Optional[float] = None

    extras: dict = field(default_factory=dict)
    meta: CanonicalMeta = field(
        default_factory=lambda: CanonicalMeta.empty("unknown", "parse_error"))

    def has_runs_data(self) -> bool:
        """Convenience: is enough data present for Pythagorean expectancy?
        (points scored AND allowed present and positive on non-empty data.)"""
        return (
            not self.meta.is_empty
            and self.points_scored is not None
            and self.points_allowed is not None
            and self.points_scored > 0
        )

    @classmethod
    def empty(cls, source_name: str, reason: EmptyReason, detail: str = "",
              raw_query: Optional[dict] = None, team_id: Optional[str] = None,
              season: Optional[int] = None) -> "TeamStats":
        return cls(team_id=team_id, season=season,
                   meta=CanonicalMeta.empty(source_name, reason, detail,
                                            raw_query))


@dataclass
class PlayerStats:
    """Canonical player-level stats. Sport-specific fields (chess rating, MLB
    ERA, ...) live in ``extras``."""

    player_id: Optional[str] = None
    player_name: Optional[str] = None
    season: Optional[int] = None
    games_played: Optional[int] = None

    extras: dict = field(default_factory=dict)
    meta: CanonicalMeta = field(
        default_factory=lambda: CanonicalMeta.empty("unknown", "parse_error"))

    @classmethod
    def empty(cls, source_name: str, reason: EmptyReason, detail: str = "",
              raw_query: Optional[dict] = None, player_id: Optional[str] = None,
              player_name: Optional[str] = None,
              season: Optional[int] = None) -> "PlayerStats":
        return cls(player_id=player_id, player_name=player_name, season=season,
                   meta=CanonicalMeta.empty(source_name, reason, detail,
                                            raw_query))


@dataclass
class WeatherSnapshot:
    """Canonical weather data at a point in time."""

    temperature_f: Optional[float] = None
    wind_speed_mph: Optional[float] = None
    wind_direction_deg: Optional[float] = None
    precipitation_probability: Optional[float] = None
    is_outdoor_relevant: bool = True
    location_lat: Optional[float] = None
    location_lng: Optional[float] = None
    forecast_for: Optional[str] = None    # ISO timestamp the forecast applies to

    extras: dict = field(default_factory=dict)
    meta: CanonicalMeta = field(
        default_factory=lambda: CanonicalMeta.empty("unknown", "parse_error"))

    @classmethod
    def empty(cls, source_name: str, reason: EmptyReason, detail: str = "",
              raw_query: Optional[dict] = None) -> "WeatherSnapshot":
        return cls(meta=CanonicalMeta.empty(source_name, reason, detail,
                                            raw_query))


@dataclass
class InjuryReport:
    """Canonical injury report. ``injuries`` is a list of
    ``{player, status, description}`` dicts."""

    team_id: Optional[str] = None
    injuries: list = field(default_factory=list)

    extras: dict = field(default_factory=dict)
    meta: CanonicalMeta = field(
        default_factory=lambda: CanonicalMeta.empty("unknown", "parse_error"))

    @classmethod
    def empty(cls, source_name: str, reason: EmptyReason, detail: str = "",
              raw_query: Optional[dict] = None,
              team_id: Optional[str] = None) -> "InjuryReport":
        return cls(team_id=team_id,
                   meta=CanonicalMeta.empty(source_name, reason, detail,
                                            raw_query))


@dataclass
class MarketOdds:
    """Canonical odds/quotes from a venue (Kalshi, Polymarket)."""

    market_id: Optional[str] = None
    yes_bid: Optional[float] = None
    yes_ask: Optional[float] = None
    no_bid: Optional[float] = None
    no_ask: Optional[float] = None
    volume: Optional[float] = None

    extras: dict = field(default_factory=dict)
    meta: CanonicalMeta = field(
        default_factory=lambda: CanonicalMeta.empty("unknown", "parse_error"))

    @classmethod
    def empty(cls, source_name: str, reason: EmptyReason, detail: str = "",
              raw_query: Optional[dict] = None,
              market_id: Optional[str] = None) -> "MarketOdds":
        return cls(market_id=market_id,
                   meta=CanonicalMeta.empty(source_name, reason, detail,
                                            raw_query))
