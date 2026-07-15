"""Today's MLB slate and game-time awareness.

Single responsibility: answer "which games are happening now / about to start,
what is their live state, and which game is THIS player in?" from the MLB Stats
API schedule. The niche uses it to (1) focus only on the day's handful of games
instead of re-pricing far-future slates, and (2) resolve a player prop's
opposing team and venue by finding the game the named pitcher/batter is in.

Holds no prediction math and no Kalshi/ticker concepts — it speaks games, start
times, and live state only. Never raises: a missing API or unparsable time
degrades to an empty slate / unknown state so a scan never crashes.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# Game-state buckets the niche gates on.
LIVE = "live"
FINAL = "final"
PREGAME = "pregame"      # lineups/odds firming up — the action window for props
SCHEDULED = "scheduled"  # later today / not yet near first pitch
UNKNOWN = "unknown"

# How close to first pitch a SCHEDULED game flips to PREGAME (props/lineups post).
DEFAULT_PREGAME_HOURS = 3.0


class MLBSlate:
    """A read-through view of the day's games. Cheap to build per scan — the
    schedule fetch is cached inside the data source."""

    def __init__(self, mlb_api, now_fn=time.time,
                 pregame_hours: float = DEFAULT_PREGAME_HOURS) -> None:
        self._api = mlb_api
        self._now_fn = now_fn
        self._pregame_hours = pregame_hours
        self._cache: list[dict] | None = None

    # ------------------------------------------------------------------
    def games(self) -> list[dict]:
        """The day's games, normalized by the data source — *the day* being the
        current **Central** calendar date (the operator's day), fetched as a
        single date.

        Central, not UTC, is the fix that keeps an evening scan on TODAY's games:
        UTC rolls past midnight at ~7 PM Central, so a UTC "today" would swap the
        board to tomorrow's (and the next day's) slate mid-evening and drop the
        games still being played. A single-date fetch (the MLB API keys games to
        their official local date, so late starts are included) means the command
        center shows only that day's games, all day. Empty when unavailable."""
        if self._cache is not None:
            return self._cache
        out: list[dict] = []
        if self._api is not None and hasattr(self._api, "get_schedule"):
            day = self._central_date()
            try:
                out = list(self._api.get_schedule(day) or [])
            except Exception as exc:  # noqa: BLE001 — empty slate is valid
                log.info("mlb slate: schedule fetch failed: %s", exc)
                out = []
        self._cache = out
        return out

    def _central_date(self) -> str:
        """The slate's clock as a Central calendar date (``YYYY-MM-DD``). Driven by
        the slate's own ``now_fn`` so tests stay deterministic and the date rolls
        over exactly at Central midnight. Delegates to the shared
        ``slate_window`` rule so MLB and basketball anchor 'today' identically —
        one rollover rule, no per-sport fork."""
        from core.slate_window import slate_day
        return slate_day(self._now_fn())

    def game_state(self, game: dict) -> str:
        """LIVE / FINAL / PREGAME / SCHEDULED / UNKNOWN for one game, from its
        status string and start time."""
        status = str((game or {}).get("status", "")).lower()
        if "final" in status or "completed" in status or "game over" in status:
            return FINAL
        if ("progress" in status or "live" in status
                or "manager challenge" in status or "replay" in status):
            return LIVE
        start = _game_epoch(game)
        if start is not None:
            hours_out = (start - self._now_fn()) / 3600.0
            if hours_out <= 0:
                return LIVE  # started but status not yet updated
            if hours_out <= self._pregame_hours:
                return PREGAME
            return SCHEDULED
        if "pre-game" in status or "warmup" in status or "delayed" in status:
            return PREGAME
        if "scheduled" in status:
            return SCHEDULED
        return UNKNOWN

    def is_actionable(self, game: dict) -> bool:
        """A game whose props are worth pricing now: in its pre-game window or
        live (where data is firmest and the market is open)."""
        return self.game_state(game) in (PREGAME, LIVE)

    def find_games_for_pitcher(self, name: str) -> list[dict]:
        """ALL games the named starter is a probable pitcher in today (usually
        one; two only in the rare DH double-start). Folded-name match."""
        key = normalize_player_name(name)
        if not key:
            return []
        out: list[dict] = []
        for g in self.games():
            for role in ("probable_pitcher_home", "probable_pitcher_away"):
                if normalize_player_name(g.get(role) or "") == key:
                    out.append(g)
                    break
        return out

    def find_game_for_pitcher(self, name: str) -> dict | None:
        """The (first) game the named starter is the probable pitcher in, or
        None. Kept for callers that don't disambiguate; doubleheader-safe
        resolution uses ``find_games_for_pitcher`` + game_disambiguation."""
        games = self.find_games_for_pitcher(name)
        return games[0] if games else None

    def find_games_for_team(self, team_id) -> list[dict]:
        """ALL games the given team is playing today (two on a doubleheader).
        The doubleheader-safe batter resolution disambiguates among these."""
        if not team_id:
            return []
        try:
            tid = int(team_id)
        except (TypeError, ValueError):
            return []
        return [g for g in self.games()
                if g.get("home_id") == tid or g.get("away_id") == tid]

    def find_game_for_team(self, team_id) -> dict | None:
        """The (first) game the given team is playing today, or None. Kept for
        callers that don't disambiguate."""
        games = self.find_games_for_team(team_id)
        return games[0] if games else None

    def opponent_of(self, game: dict, *, is_home: bool) -> dict:
        """The opposing team's ``{team_id, name}`` for a side of a game."""
        if is_home:
            return {"team_id": game.get("away_id"), "name": game.get("away_team")}
        return {"team_id": game.get("home_id"), "name": game.get("home_team")}


def game_start_epoch(game_datetime) -> float | None:
    """UTC epoch for an ISO game start time, or None when unparsable. Public so
    the live board / game-start notifications can compute time-to-first-pitch
    from a board entry that carries only ``game_datetime``."""
    return _game_epoch({"game_datetime": game_datetime})


def _game_epoch(game: dict) -> float | None:
    """The game's start time as a UTC epoch, or None when unparsable. Accepts the
    Stats API ISO form (``2026-06-20T16:05:00Z``)."""
    raw = (game or {}).get("game_datetime")
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()
