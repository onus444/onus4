"""Chess.com public data API source (https://api.chess.com/pub).

No auth required; identifies itself via User-Agent per their guidelines.
Used to corroborate Lichess ratings (titled players usually have accounts on
both), to cover events hosted on Chess.com, and as the fallback rating source
when a player isn't on Lichess.

Query kinds:
    player        — ratings per time control + win/loss/draw record
    recent_games  — recent games from the monthly-archives endpoint (JSON)

Public endpoints are static-cached server-side, so we cache aggressively:
ratings 2h, games 30min.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from data_sources.base import DataSource

log = logging.getLogger(__name__)

# Chess.com stat keys → our normalized time-control names.
_TC_MAP = {
    "chess_bullet": "bullet",
    "chess_blitz": "blitz",
    "chess_rapid": "rapid",
    "chess_daily": "daily",
}

# Chess.com per-player result codes that count as a draw.
_DRAW_RESULTS = {"agreed", "repetition", "stalemate", "insufficient",
                 "50move", "timevsinsufficient"}

_KIND_TTL = {
    "player": 7200.0,        # ratings: 2h
    "recent_games": 1800.0,  # games: 30min
    "titled": 86400.0,       # titled-player lists barely change: 24h
    "tournament": 86400.0,   # finalized tournaments are immutable: 24h
}


class ChessComSource(DataSource):
    name = "chesscom"
    description = (
        "Chess.com player data: ratings per time control (with win/loss/draw "
        "record) and recent games from monthly archives. "
        "Query: {kind: 'player'|'recent_games', username: str, max: int}"
    )
    min_request_interval = 1.5
    cache_ttl = 600.0
    base_url = "https://api.chess.com/pub"

    def cache_ttl_for(self, query: dict) -> float:
        return _KIND_TTL.get(query.get("kind", "player"), self.cache_ttl)

    # ------------------------------------------------------------- fetch
    def fetch(self, query: dict) -> Any:
        kind = query.get("kind", "player")
        # Title rosters and tournaments are keyed by their own id, not a
        # username — handle them before the username guard below.
        if kind == "titled":
            title = query.get("title", "GM")
            return {"kind": kind, "title": title,
                    "data": self._get_json(f"{self.base_url}/titled/{title}")}
        if kind == "tournament":
            tid = query.get("tournament_id", "")
            if not tid:
                raise ValueError("chesscom tournament query requires "
                                 "'tournament_id'")
            detail = self._get_json(f"{self.base_url}/tournament/{tid}")
            return {"kind": kind, "id": tid, "detail": detail,
                    "players": self._collect_tournament_players(detail)}

        username = query.get("username", "")
        if not username:
            raise ValueError("chesscom query requires 'username'")
        if kind == "player":
            return {
                "kind": kind,
                "username": username,
                "stats": self._get_json(f"{self.base_url}/player/{username}/stats"),
            }
        if kind == "recent_games":
            # Monthly archives: list of month URLs, newest last. Pull the
            # most recent month(s) until we have enough games.
            archives = self._get_json(
                f"{self.base_url}/player/{username}/games/archives"
            ).get("archives", [])
            want = int(query.get("max", 20))
            games: list[dict] = []
            for url in reversed(archives[-3:]):     # at most 3 months back
                self._throttle()
                games = self._get_json(url).get("games", []) + games
                if len(games) >= want:
                    break
            return {"kind": kind, "username": username, "data": games}
        raise ValueError(f"unknown chesscom query kind: {kind}")

    def _collect_tournament_players(self, detail: dict) -> list[dict]:
        """Walk a tournament's final round/groups to a flat player-standings
        list. Tolerant of the API's nesting (rounds → groups → players) and of
        endpoints that expose ``players`` directly."""
        if not isinstance(detail, dict):
            return []
        if detail.get("players"):
            return detail["players"]
        rounds = detail.get("rounds", []) or []
        if not rounds:
            return []
        try:
            self._throttle()
            round_data = self._get_json(rounds[-1])
        except Exception as exc:  # noqa: BLE001 — degrade to no standings
            log.info("chesscom: tournament round fetch failed: %s", exc)
            return []
        if round_data.get("players"):
            return round_data["players"]
        players: list[dict] = []
        for group_url in (round_data.get("groups", []) or []):
            try:
                self._throttle()
                players.extend(self._get_json(group_url).get("players", []) or [])
            except Exception as exc:  # noqa: BLE001
                log.info("chesscom: tournament group fetch failed: %s", exc)
        return players

    # --------------------------------------------------------- normalize
    def normalize(self, raw: Any) -> list[dict]:
        kind = raw.get("kind", "player")
        if kind == "titled":
            title = raw.get("title", "")
            players = (raw.get("data", {}) or {}).get("players", []) or []
            return [{"source": self.name, "record_type": "titled_player",
                     "player": str(u).lower(), "title": title,
                     "fetched_at": time.time()} for u in players]
        if kind == "tournament":
            ranked = sorted(raw.get("players", []) or [],
                            key=lambda p: p.get("points", 0) or 0, reverse=True)
            out = []
            for place, p in enumerate(ranked, 1):
                out.append({
                    "source": self.name,
                    "record_type": "tt_result",
                    "tournament_id": raw.get("id", ""),
                    "handle": str(p.get("username", "")).lower(),
                    "rating_at_event": p.get("rating") or p.get("old_rating"),
                    "final_place": p.get("placement") or place,
                    "score": p.get("points"),
                    "fetched_at": time.time(),
                })
            return out
        username = raw.get("username", "").lower()
        if kind == "player":
            out = []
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
                    "wins": rec.get("win", 0),
                    "losses": rec.get("loss", 0),
                    "draws": rec.get("draw", 0),
                    "prov": total < 10,
                    "fetched_at": time.time(),
                })
            return out
        if kind == "recent_games":
            games = sorted(raw.get("data", []) or [],
                           key=lambda g: g.get("end_time", 0), reverse=True)
            return [self._normalize_game(g, username) for g in games]
        return []

    def _normalize_game(self, g: dict, me: str) -> dict:
        white = (g.get("white", {}) or {})
        black = (g.get("black", {}) or {})
        white_name = str(white.get("username", "")).lower()
        black_name = str(black.get("username", "")).lower()
        mine = white if white_name == me else black
        res = str(mine.get("result", ""))
        if res == "win":
            result = 1.0
        elif res in _DRAW_RESULTS:
            result = 0.5
        else:
            result = 0.0
        winner = (white_name if white.get("result") == "win"
                  else black_name if black.get("result") == "win" else None)
        end_time = float(g.get("end_time", 0) or 0)
        # "eco" is a URL to the opening page; keep the readable tail.
        eco = str(g.get("eco", "")).rstrip("/").rsplit("/", 1)[-1]
        return {
            "source": self.name,
            "record_type": "game",
            "player": me,
            "result": result,
            "white": white_name,
            "black": black_name,
            "winner": winner,
            "white_rating": white.get("rating"),
            "black_rating": black.get("rating"),
            "opening_eco": eco,
            "time_control": g.get("time_class", ""),
            "played_at": end_time,
            "date": time.strftime("%Y-%m-%d", time.gmtime(end_time))
                    if end_time else "",
            "fetched_at": time.time(),
        }

    # ------------------------------------------------ convenience methods
    def get_player_stats(self, username: str) -> list[dict]:
        """Rating records (blitz/rapid/bullet/daily) with W/L/D, or []."""
        try:
            return self.get({"kind": "player", "username": username})
        except Exception as exc:  # noqa: BLE001
            # DEBUG, not INFO: the titled-player bootstrap sweeps thousands of
            # handles and a fraction 404 (renamed/closed accounts). The per-100
            # batch-progress line is the bootstrap's INFO-level signal instead.
            log.debug("chesscom: player %r lookup failed: %s", username, exc)
            return []

    def get_recent_games(self, username: str, max: int = 20) -> list[dict]:
        try:
            records = self.get({"kind": "recent_games", "username": username,
                                "max": max})
            return records[:max]
        except Exception as exc:  # noqa: BLE001
            log.info("chesscom: recent games for %r failed: %s", username, exc)
            return []

    def get_titled_players(self, title: str = "GM") -> list[str]:
        """Usernames holding a given title (GM/IM/FM/...). [] on failure."""
        try:
            return [r["player"] for r in self.get({"kind": "titled",
                                                    "title": title})]
        except Exception as exc:  # noqa: BLE001
            log.info("chesscom: titled list %r failed: %s", title, exc)
            return []

    def get_tournament_results(self, tournament_id: str) -> list[dict]:
        """Final standings for a tournament id, ranked, or [] on failure."""
        try:
            return self.get({"kind": "tournament",
                             "tournament_id": tournament_id})
        except Exception as exc:  # noqa: BLE001
            log.info("chesscom: tournament %r failed: %s", tournament_id, exc)
            return []

    def health_query(self) -> dict:
        return {"kind": "player", "username": "hikaru"}
