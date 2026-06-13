"""PandaScore esports data source — the canonical esports feed going forward.

PandaScore (https://pandascore.co) covers CS2, LoL, Valorant, CoD, Overwatch,
and Dota with a documented REST API: past results (for Elo fitting) and
upcoming matches (for scheduling), plus team metadata. A free developer token
raises rate limits; without a token the source degrades to ``healthy=False``
and returns ``[]`` so the esports niche transparently falls back to the bundled
offline sample feed rather than silently pretending it has live data.

Why PandaScore over HLTV scraping: HLTV has no official API and scraping is
ToS-gray and brittle. PandaScore is a stable, multi-title, official API — the
right canonical source for real team strength across games.

The ``normalize`` contract matches ``data_sources/esports_hltv.py`` exactly
(team_a, team_b, winner, played_at, event_tier) so the esports niche/model
consume PandaScore with zero changes — sources are swappable by construction.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from config import cfg_get
from data_sources.base import DataSource

log = logging.getLogger(__name__)

# Kalshi-side / niche-side game slug → PandaScore videogame path segment.
_GAME_PATHS = {
    "cs2": "csgo", "csgo": "csgo", "counter-strike": "csgo",
    "lol": "lol", "league of legends": "lol",
    "valorant": "valorant", "val": "valorant",
    "cod": "cod", "call of duty": "cod",
    "ow": "ow", "overwatch": "ow",
    "dota": "dota2", "dota 2": "dota2", "dota2": "dota2",
}

# PandaScore tournament tier letter → our 1=big-LAN .. 3=online-qualifier scale.
_TIER_MAP = {"s": 1, "a": 1, "b": 2, "c": 3, "d": 3}


class PandaScoreSource(DataSource):
    name = "pandascore"
    description = (
        "PandaScore esports results and schedule (CS2, LoL, Valorant, CoD, "
        "Overwatch, Dota). Query: {kind: 'matches', game: 'cs2'|'lol'|..., "
        "team: optional str} for recent finished matches (winners, dates, "
        "event tier — feeds the Elo fit) or {kind: 'upcoming', game: ...} for "
        "scheduled matches. Requires PANDASCORE_API_KEY for live data."
    )
    # PandaScore free tier is ~100 req/hour; ~36s between calls is safely under.
    min_request_interval = 1.5
    cache_ttl = 900.0

    def __init__(self, config=None) -> None:
        super().__init__()
        self.base_url = cfg_get(config, "pandascore_api_base",
                                "https://api.pandascore.co")
        self.api_key = cfg_get(config, "pandascore_api_key", "") \
            or os.environ.get("PANDASCORE_API_KEY", "")
        self.has_key = bool(self.api_key)
        if self.api_key:
            self._session.headers["Authorization"] = f"Bearer {self.api_key}"
        self._session.headers["Accept"] = "application/json"

    def fetch(self, query: dict) -> Any:
        if not self.has_key:
            # No token → no live data. Return an explicit empty marker so the
            # niche can fall back; never raise (a dead optional feed is a [],
            # not a crash).
            return {"backend": "nokey", "data": []}
        game = str(query.get("game", "cs2")).lower()
        path_game = _GAME_PATHS.get(game, "csgo")
        kind = query.get("kind", "matches")
        endpoint = "matches/upcoming" if kind == "upcoming" else "matches/past"
        params = {"per_page": int(query.get("per_page", 50)),
                  "sort": "-begin_at"}
        if query.get("team"):
            params["search[name]"] = query["team"]
        url = f"{self.base_url}/{path_game}/{endpoint}"
        return {"backend": "api", "kind": kind,
                "data": self._get_json(url, params=params)}

    def normalize(self, raw: Any) -> list[dict]:
        if raw.get("backend") != "api":
            return []
        now = time.time()
        out = []
        for m in raw.get("data", []) or []:
            opponents = m.get("opponents", []) or []
            teams = [(o.get("opponent", {}) or {}).get("name", "")
                     for o in opponents]
            if len(teams) < 2 or not teams[0] or not teams[1]:
                continue
            team_a, team_b = teams[0].lower(), teams[1].lower()
            winner = ""
            wid = m.get("winner_id")
            if wid is not None:
                for o in opponents:
                    op = o.get("opponent", {}) or {}
                    if op.get("id") == wid:
                        winner = (op.get("name", "") or "").lower()
                        break
            played_at = _parse_iso(m.get("begin_at") or m.get("scheduled_at"))
            tier = (m.get("tournament", {}) or {}).get("tier", "")
            out.append({
                "source": self.name,
                "record_type": "match",
                "team_a": team_a,
                "team_b": team_b,
                "winner": winner,
                "played_at": played_at or now,
                "event_tier": _TIER_MAP.get(str(tier).lower(), 2),
                "league": (m.get("league", {}) or {}).get("name", ""),
                "sample_data": False,
                "fetched_at": now,
            })
        return out

    def health_check(self):
        if not self.has_key:
            from data_sources.base import SourceHealth
            return SourceHealth(
                self.name, False, 0.0,
                detail="no PANDASCORE_API_KEY — esports falls back to sample data")
        return super().health_check()

    def health_query(self) -> dict:
        return {"kind": "matches", "game": "cs2", "per_page": 1}


def _parse_iso(raw) -> float:
    if not raw:
        return 0.0
    import datetime
    try:
        return datetime.datetime.fromisoformat(
            str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
