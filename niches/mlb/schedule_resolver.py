"""MLB schedule cross-validation — ticker matchup vs. the MLB Stats API truth.

Single responsibility: given a parsed ticker's game date and the two resolved
team ids, find the ACTUAL scheduled game and report the authoritative home/away
team (so venue, weather, and the home-field bonus key off the real home team) —
or that the encoded matchup is absent / contradicted by the published schedule.

Why this exists: the Kalshi ticker's ``AWAY+HOME`` order is a convention, not
ground truth. The ticker parser already derives home = the second code, but
nothing confirmed that the encoded pairing actually plays on that date. When the
schedule HAS been published, the API is the source of truth; when it has NOT
(far-future games the API hasn't loaded yet), we must NOT suppress a legitimate
market — so the resolver distinguishes the two cases explicitly.

Pure lookup over an injected ``mlb_api`` (must expose ``get_schedule(start,
end)``): no model math, no niche imports, never raises. Matches within a +/-1 day
window so a UTC-vs-local off-by-one in the ticker date still resolves.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

# Resolution outcomes.
MATCHED = "matched"              # the exact two-team game was found on/near date
NOT_PUBLISHED = "not_published"  # the date's slate isn't in the API yet (far-out)
MISMATCH = "mismatch"            # the date's slate IS published but lacks this pair


@dataclass
class ScheduleResolution:
    """The authoritative schedule answer for one ticker pairing."""

    status: str
    game: dict | None = None
    home_id: int | None = None
    away_id: int | None = None
    venue: str | None = None
    game_id: object | None = None
    game_datetime: str | None = None
    note: str = ""

    @property
    def matched(self) -> bool:
        return self.status == MATCHED


def _window(game_date: str) -> tuple[str, str]:
    """``(date-1, date+1)`` ISO strings, or ``(date, date)`` if unparseable."""
    try:
        d = datetime.strptime(game_date, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return game_date, game_date
    return (d - timedelta(days=1)).isoformat(), (d + timedelta(days=1)).isoformat()


class MLBScheduleResolver:
    """Resolves a ticker pairing to the real scheduled game, or reports why not."""

    def __init__(self, mlb_api=None) -> None:
        self.mlb_api = mlb_api

    def resolve(self, game_date, team_a_id, team_b_id) -> ScheduleResolution:
        """Cross-validate ``{team_a_id, team_b_id}`` on ``game_date`` against the
        MLB Stats API schedule. Never raises — any failure to consult the API
        degrades to ``NOT_PUBLISHED`` (trust the ticker), never to a wrong
        abstention."""
        if not game_date or team_a_id is None or team_b_id is None:
            return ScheduleResolution(NOT_PUBLISHED, note="insufficient inputs")
        api = self.mlb_api
        if api is None or not hasattr(api, "get_schedule"):
            return ScheduleResolution(NOT_PUBLISHED, note="no schedule api")
        start, end = _window(game_date)
        try:
            games = api.get_schedule(start, end) or []
        except Exception as exc:  # noqa: BLE001 — a dead lookup ≠ a wrong abstain
            log.info("mlb schedule cross-validation failed for %s: %s",
                     game_date, exc)
            return ScheduleResolution(NOT_PUBLISHED, note="schedule fetch failed")
        if not games:
            return ScheduleResolution(NOT_PUBLISHED,
                                      note="schedule empty for window")

        want = {team_a_id, team_b_id}
        for g in games:
            if {g.get("home_id"), g.get("away_id")} == want:
                return ScheduleResolution(
                    MATCHED, game=g, home_id=g.get("home_id"),
                    away_id=g.get("away_id"), venue=g.get("venue"),
                    game_id=g.get("game_id"),
                    game_datetime=g.get("game_datetime"),
                    note="matched on team set")

        # No game with this exact pairing in the window. Only call it a real
        # contradiction when the TARGET date's slate is actually published;
        # otherwise it's just a not-yet-loaded far-future date.
        on_target = [g for g in games if g.get("game_date") == game_date]
        if on_target:
            return ScheduleResolution(
                MISMATCH,
                note=(f"{len(on_target)} game(s) published on {game_date} but "
                      "none has this team pairing"))
        return ScheduleResolution(NOT_PUBLISHED,
                                  note="target date not yet published")
