"""Lichess public API source (https://lichess.org/api).

Generous, well-documented public API. An optional token (LICHESS_API_TOKEN)
raises rate limits but is not required for the endpoints we use.

Query kinds:
    player        — ratings per time control (with RD)
    recent_games  — recent rated games (NDJSON), normalized per-player AND
                    with full white/black/winner/rating/opening fields
    tournaments   — upcoming/started arena tournaments (the public API has
                    no global Swiss listing — Swiss events are per-team —
                    so this covers arenas)
    pairings      — games of one tournament (round pairings where available)

Rate limits: ~1 req/sec unauthenticated; a token allows faster polling.
Per-endpoint cache TTLs below keep us well under either budget.
"""

from __future__ import annotations

import json as _json
import logging
import os
import time
from typing import Any

from data_sources.base import DataSource

log = logging.getLogger(__name__)

# Volatility-matched cache TTLs per query kind (seconds).
_KIND_TTL = {
    "player": 3600.0,        # ratings move slowly — 1 hour per spec
    "recent_games": 1800.0,
    "tournaments": 900.0,
    "pairings": 300.0,       # live-ish during an event
}


class LichessSource(DataSource):
    name = "lichess"
    description = (
        "Lichess player data: current ratings per time control (with rating "
        "deviation), recent game results, upcoming arena tournaments, and "
        "tournament pairings. Query: {kind: 'player'|'recent_games'|"
        "'tournaments'|'pairings', username: str, tournament_id: str, "
        "time_control: 'blitz'|'rapid'|'classical'|'bullet'}"
    )
    min_request_interval = 1.0
    cache_ttl = 600.0
    base_url = "https://lichess.org/api"

    def __init__(self) -> None:
        super().__init__()
        token = os.environ.get("LICHESS_API_TOKEN", "")
        if token:
            self._session.headers["Authorization"] = f"Bearer {token}"
            self.min_request_interval = 0.5     # token raises the budget

    def cache_ttl_for(self, query: dict) -> float:
        return _KIND_TTL.get(query.get("kind", ""), self.cache_ttl)

    # ------------------------------------------------------------- fetch
    def fetch(self, query: dict) -> Any:
        kind = query.get("kind", "player")
        if kind == "tournaments":
            return {"kind": kind,
                    "data": self._get_json(f"{self.base_url}/tournament")}
        if kind == "pairings":
            tid = query.get("tournament_id", "")
            if not tid:
                raise ValueError("lichess pairings query requires 'tournament_id'")
            return {"kind": kind, "tournament_id": tid,
                    "data": self._get_ndjson(
                        f"{self.base_url}/tournament/{tid}/games",
                        params={"moves": "false"})}

        username = query.get("username", "")
        if not username:
            raise ValueError("lichess query requires 'username'")
        if kind == "player":
            return {"kind": kind,
                    "data": self._get_json(f"{self.base_url}/user/{username}")}
        if kind == "recent_games":
            params = {
                "max": int(query.get("max", 30)),
                "moves": "false",
                "rated": "true",
                "opening": "true",
            }
            perf_type = query.get("perf_type", "")
            if perf_type:
                params["perfType"] = perf_type
            return {"kind": kind, "username": username,
                    "data": self._get_ndjson(
                        f"{self.base_url}/games/user/{username}",
                        params=params)}
        raise ValueError(f"unknown lichess query kind: {kind}")

    def _get_ndjson(self, url: str, params: dict | None = None) -> list[dict]:
        resp = self._session.get(
            url, params=params,
            headers={"Accept": "application/x-ndjson"}, timeout=20)
        resp.raise_for_status()
        return [_json.loads(line) for line in resp.text.splitlines()
                if line.strip()]

    # --------------------------------------------------------- normalize
    def normalize(self, raw: Any) -> list[dict]:
        kind = raw.get("kind")
        if kind == "player":
            u = raw["data"]
            perfs = u.get("perfs", {})
            out = []
            for tc, perf in perfs.items():
                if not isinstance(perf, dict) or "rating" not in perf:
                    continue
                out.append({
                    "source": self.name,
                    "record_type": "rating",
                    "player": u.get("username", "").lower(),
                    "time_control": tc,
                    "rating": perf.get("rating"),
                    "rd": perf.get("rd", 60),         # rating deviation
                    "games": perf.get("games", 0),
                    "prov": perf.get("prov", False),  # provisional rating
                    "fetched_at": time.time(),
                })
            return out
        if kind == "recent_games":
            me = raw.get("username", "").lower()
            return [self._normalize_game(g, me) for g in raw["data"]]
        if kind == "tournaments":
            out = []
            data = raw.get("data", {}) or {}
            for bucket in ("created", "started"):
                for t in data.get(bucket, []) or []:
                    clock = t.get("clock", {}) or {}
                    variant = t.get("variant", "")
                    if isinstance(variant, dict):
                        variant = variant.get("key", "")
                    out.append({
                        "source": self.name,
                        "record_type": "tournament",
                        "id": t.get("id", ""),
                        "name": t.get("fullName", ""),
                        "starts_at": (t.get("startsAt", 0) or 0) / 1000.0,
                        "time_control": (t.get("perf", {}) or {}).get("key", ""),
                        "clock": f"{int(clock.get('limit', 0)) // 60}+"
                                 f"{clock.get('increment', 0)}",
                        "variant": variant or "standard",
                        "estimated_players": t.get("nbPlayers", 0),
                        "status": bucket,
                        "fetched_at": time.time(),
                    })
            return out
        if kind == "pairings":
            out = []
            for g in raw.get("data", []) or []:
                players = g.get("players", {}) or {}
                white = ((players.get("white", {}) or {}).get("user", {})
                         or {}).get("name", "")
                black = ((players.get("black", {}) or {}).get("user", {})
                         or {}).get("name", "")
                out.append({
                    "source": self.name,
                    "record_type": "pairing",
                    "tournament_id": raw.get("tournament_id", ""),
                    "white": white,
                    "black": black,
                    "winner": g.get("winner"),  # "white"|"black"|None
                    "status": g.get("status", ""),
                    "fetched_at": time.time(),
                })
            return out
        return []

    def _normalize_game(self, g: dict, me: str) -> dict:
        players = g.get("players", {})
        white_user = (players.get("white", {}).get("user", {}) or {})
        black_user = (players.get("black", {}).get("user", {}) or {})
        white = white_user.get("name", "").lower()
        black = black_user.get("name", "").lower()
        winner = g.get("winner")  # "white" | "black" | None (draw)
        my_color = "white" if white == me else "black"
        result = 0.5 if winner is None else (1.0 if winner == my_color else 0.0)
        played_at = (g.get("lastMoveAt", 0) or 0) / 1000.0
        return {
            "source": self.name,
            "record_type": "game",
            # Per-player view (what the form features consume):
            "player": me,
            "result": result,
            # Full game view:
            "white": white,
            "black": black,
            "winner": white if winner == "white"
                      else black if winner == "black" else None,
            "white_rating": players.get("white", {}).get("rating"),
            "black_rating": players.get("black", {}).get("rating"),
            "opening_eco": (g.get("opening", {}) or {}).get("eco", ""),
            "time_control": g.get("speed", ""),
            "played_at": played_at,
            "date": time.strftime("%Y-%m-%d", time.gmtime(played_at))
                    if played_at else "",
            "fetched_at": time.time(),
        }

    # ------------------------------------------------ convenience methods
    def get_upcoming_tournaments(self, variants: list[str] | None = None,
                                 max_hours_ahead: float = 48) -> list[dict]:
        """Arena tournaments starting within the window (already-started
        included with status='started')."""
        variants = variants or ["standard"]
        horizon = time.time() + max_hours_ahead * 3600
        try:
            records = self.get({"kind": "tournaments"})
        except Exception as exc:  # noqa: BLE001 — a dead feed is a [] not a crash
            log.warning("lichess: tournament fetch failed: %s", exc)
            return []
        return [t for t in records
                if t["variant"] in variants and t["starts_at"] <= horizon]

    def get_player_rating(self, username: str,
                          speed: str = "blitz") -> dict | None:
        """Current rating + RD for one player/speed (1h cache), or None."""
        try:
            records = self.get({"kind": "player", "username": username})
        except Exception as exc:  # noqa: BLE001
            log.info("lichess: player %r lookup failed: %s", username, exc)
            return None
        return next((r for r in records if r["time_control"] == speed
                     and r.get("rating") is not None), None)

    def get_recent_games(self, username: str, max: int = 20,
                         perf_type: str = "blitz") -> list[dict]:
        try:
            return self.get({"kind": "recent_games", "username": username,
                             "max": max, "perf_type": perf_type})
        except Exception as exc:  # noqa: BLE001
            log.info("lichess: recent games for %r failed: %s", username, exc)
            return []

    def get_tournament_pairings(self, tournament_id: str) -> list[dict]:
        try:
            return self.get({"kind": "pairings",
                             "tournament_id": tournament_id})
        except Exception as exc:  # noqa: BLE001
            log.info("lichess: pairings for %r unavailable: %s",
                     tournament_id, exc)
            return []

    def health_query(self) -> dict:
        # Lichess's own bot account: always exists, tiny payload.
        return {"kind": "player", "username": "lichess"}
