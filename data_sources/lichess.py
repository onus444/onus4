"""Lichess public API source (https://lichess.org/api).

Generous, well-documented public API. An optional token (LICHESS_API_TOKEN)
raises rate limits but is not required for the endpoints we use.
"""

from __future__ import annotations

import os
import time
from typing import Any

from data_sources.base import DataSource


class LichessSource(DataSource):
    name = "lichess"
    description = (
        "Lichess player data: current ratings per time control (with rating "
        "deviation), recent game results, and tournament withdrawal status. "
        "Query: {kind: 'player'|'recent_games', username: str, "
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

    def fetch(self, query: dict) -> Any:
        kind = query.get("kind", "player")
        username = query.get("username", "")
        if not username:
            raise ValueError("lichess query requires 'username'")
        if kind == "player":
            return {"kind": kind,
                    "data": self._get_json(f"{self.base_url}/user/{username}")}
        if kind == "recent_games":
            # NDJSON endpoint; cap at 30 games for form calculation.
            resp = self._session.get(
                f"https://lichess.org/api/games/user/{username}",
                params={"max": 30, "moves": "false", "rated": "true"},
                headers={"Accept": "application/x-ndjson"},
                timeout=20,
            )
            resp.raise_for_status()
            import json as _json
            games = [_json.loads(line) for line in resp.text.splitlines() if line.strip()]
            return {"kind": kind, "username": username, "data": games}
        raise ValueError(f"unknown lichess query kind: {kind}")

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
            out = []
            for g in raw["data"]:
                players = g.get("players", {})
                white = (players.get("white", {}).get("user", {}) or {}).get("name", "").lower()
                winner = g.get("winner")  # "white" | "black" | None (draw)
                my_color = "white" if white == me else "black"
                result = 0.5 if winner is None else (1.0 if winner == my_color else 0.0)
                out.append({
                    "source": self.name,
                    "record_type": "game",
                    "player": me,
                    "result": result,
                    "time_control": g.get("speed", ""),
                    "played_at": (g.get("lastMoveAt", 0) or 0) / 1000.0,
                    "fetched_at": time.time(),
                })
            return out
        return []

    def health_query(self) -> dict:
        # Lichess's own bot account: always exists, tiny payload.
        return {"kind": "player", "username": "lichess"}
