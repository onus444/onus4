"""Chess.com public data API source (https://api.chess.com/pub).

No auth required; identifies itself via User-Agent per their guidelines.
Used to corroborate Lichess ratings (titled players usually have accounts on
both) and to cover events hosted on Chess.com.
"""

from __future__ import annotations

import time
from typing import Any

from data_sources.base import DataSource

# Chess.com stat keys → our normalized time-control names.
_TC_MAP = {
    "chess_bullet": "bullet",
    "chess_blitz": "blitz",
    "chess_rapid": "rapid",
    "chess_daily": "daily",
}


class ChessComSource(DataSource):
    name = "chesscom"
    description = (
        "Chess.com player data: ratings per time control and recent results. "
        "Query: {kind: 'player', username: str}"
    )
    min_request_interval = 1.5
    cache_ttl = 600.0
    base_url = "https://api.chess.com/pub"

    def fetch(self, query: dict) -> Any:
        username = query.get("username", "")
        if not username:
            raise ValueError("chesscom query requires 'username'")
        return {
            "username": username,
            "stats": self._get_json(f"{self.base_url}/player/{username}/stats"),
        }

    def normalize(self, raw: Any) -> list[dict]:
        out = []
        username = raw.get("username", "").lower()
        for key, tc in _TC_MAP.items():
            block = raw.get("stats", {}).get(key)
            if not block:
                continue
            last = block.get("last", {})
            rec = block.get("record", {})
            total = sum(rec.get(k, 0) for k in ("win", "loss", "draw"))
            out.append({
                "source": self.name,
                "record_type": "rating",
                "player": username,
                "time_control": tc,
                "rating": last.get("rating"),
                "rd": last.get("rd", 60),
                "games": total,
                "prov": total < 10,
                "fetched_at": time.time(),
            })
        return out

    def health_query(self) -> dict:
        return {"kind": "player", "username": "hikaru"}
