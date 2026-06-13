"""Esports match-history source.

HLTV has no official API and scrapes are brittle/ToS-gray, so this source is
built as a *generic* esports results source with two backends:

1. A configurable JSON endpoint (ONUS4_ESPORTS_API_URL) — point it at any
   service that returns match history (e.g. a self-hosted HLTV-scraper
   sidecar, PandaScore, or Abios with their auth headers via env).
2. A bundled offline sample dataset, so the esports niche is exercisable
   end-to-end (paper trading, backtests, tests) with zero network access.

The normalize() contract is the niche's real interface; swapping backends
never touches the niche. health_check degrades (healthy=False, detail set)
when running on sample data so Guardian's stale-data halt can react.
"""

from __future__ import annotations

import os
import time
from typing import Any

from data_sources.base import DataSource

# Small but realistic sample: CS2 best-of-3 results across two months.
# Team strengths are deliberately asymmetric so models fit something sensible.
_SAMPLE_MATCHES = [
    # (team_a, team_b, winner, days_ago, event_tier)  tier: 1=big LAN, 3=online qualifier
    ("vitality", "navi", "vitality", 3, 1),
    ("vitality", "faze", "vitality", 5, 1),
    ("navi", "faze", "navi", 6, 1),
    ("spirit", "vitality", "spirit", 8, 1),
    ("spirit", "navi", "spirit", 10, 1),
    ("faze", "mouz", "faze", 11, 2),
    ("mouz", "g2", "mouz", 13, 2),
    ("g2", "navi", "navi", 15, 1),
    ("vitality", "mouz", "vitality", 17, 2),
    ("spirit", "faze", "spirit", 19, 1),
    ("g2", "heroic", "g2", 21, 3),
    ("heroic", "mouz", "mouz", 23, 3),
    ("navi", "heroic", "navi", 25, 2),
    ("faze", "heroic", "faze", 27, 3),
    ("vitality", "g2", "vitality", 29, 1),
    ("spirit", "mouz", "spirit", 31, 2),
    ("navi", "mouz", "navi", 33, 2),
    ("g2", "faze", "faze", 35, 2),
    ("heroic", "spirit", "spirit", 37, 1),
    ("vitality", "heroic", "vitality", 39, 3),
    ("navi", "spirit", "spirit", 41, 1),
    ("mouz", "vitality", "vitality", 43, 1),
    ("faze", "navi", "navi", 45, 2),
    ("g2", "spirit", "spirit", 47, 1),
    ("heroic", "g2", "g2", 49, 3),
]


class EsportsSource(DataSource):
    name = "esports"
    description = (
        "Esports (CS2) match results and team form. Query: "
        "{kind: 'matches', team: optional str, game: 'cs2'}. Returns recent "
        "match records with winners, dates, and event tier."
    )
    min_request_interval = 2.0
    cache_ttl = 900.0

    def __init__(self) -> None:
        super().__init__()
        # Sprint 6: ONUS4_CS2_API_URL is canonical; the old ONUS4_ESPORTS_API_URL
        # is still honored as a backward-compat fallback.
        self.api_url = (os.environ.get("ONUS4_CS2_API_URL", "")
                        or os.environ.get("ONUS4_ESPORTS_API_URL", ""))
        self.api_key = (os.environ.get("ONUS4_CS2_API_KEY", "")
                        or os.environ.get("ONUS4_ESPORTS_API_KEY", ""))
        self.using_sample_data = not self.api_url

    def fetch(self, query: dict) -> Any:
        if self.api_url:
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else None
            return {"backend": "api",
                    "data": self._get_json(self.api_url, params=query, headers=headers)}
        return {"backend": "sample", "data": _SAMPLE_MATCHES, "team": query.get("team")}

    def normalize(self, raw: Any) -> list[dict]:
        now = time.time()
        out = []
        if raw.get("backend") == "api":
            for m in raw.get("data", []):
                out.append({
                    "source": self.name,
                    "record_type": "match",
                    "team_a": str(m.get("team_a", "")).lower(),
                    "team_b": str(m.get("team_b", "")).lower(),
                    "winner": str(m.get("winner", "")).lower(),
                    "played_at": m.get("played_at", now),
                    "event_tier": m.get("event_tier", 2),
                    "sample_data": False,
                    "fetched_at": now,
                })
        else:
            team = (raw.get("team") or "").lower()
            for a, b, w, days_ago, tier in raw["data"]:
                if team and team not in (a, b):
                    continue
                out.append({
                    "source": self.name,
                    "record_type": "match",
                    "team_a": a,
                    "team_b": b,
                    "winner": w,
                    "played_at": now - days_ago * 86400,
                    "event_tier": tier,
                    "sample_data": True,
                    "fetched_at": now,
                })
        return out

    def health_check(self):
        health = super().health_check()
        if health.healthy and self.using_sample_data:
            # Sample data "works" but isn't live — surface that honestly so
            # the feedback layer can flag it and nobody mistakes backtest
            # plumbing for a live feed.
            health.detail = "running on bundled sample data (no ONUS4_CS2_API_URL)"
        return health

    def health_query(self) -> dict:
        return {"kind": "matches", "game": "cs2"}
