"""Roll the live board to the current day — one sport-agnostic rule.

Single responsibility: decide WHICH day a board shows and WHICH games belong in
the current-day window, so the feed advances at the day boundary instead of
lagging on a stale slate. Both niches feed their raw slate through the same rule
— there is no per-sport rollover fork (MLB's slate already anchors to the Central
day this way; this is that same rule, made explicit and shared).

The day is the CENTRAL calendar date (the engine's operating day — the same clock
the thesis/receipt ``date_ct`` uses), advancing exactly at Central midnight
regardless of the server clock or a data source's own idea of "today". This is
why an evening scan stays on today's games instead of rolling to tomorrow's when
UTC passes midnight (~7pm Central), and why a 4am scan shows TODAY's scheduled
games instead of last night's finals.

The window is: games belonging to today + any game still LIVE (a late start that
spilled past midnight is still the live product). A finished game from a prior
day ages OUT of the window — it still lives at ``/games/{pk}/angles`` and
``/results`` for recaps and buyers, just not in ``feed.games``.

Pure: no I/O, no sport knowledge. The caller supplies today's date, the game's
start time, and a ``state_of(game)`` classifier; this decides membership.
"""

from __future__ import annotations

from core.timefmt import from_epoch, to_central

# The one live state that keeps a non-today game in the window (a start that ran
# past midnight). Everything else prior-day ages out.
LIVE = "live"


def slate_day(now_epoch: float) -> str:
    """Today's CENTRAL calendar date (``YYYY-MM-DD``) — the engine's operating
    day, rolling exactly at Central midnight."""
    return to_central(from_epoch(now_epoch)).date().isoformat()


def scoreboard_date(now_epoch: float) -> str:
    """Today's Central date as a bare ``YYYYMMDD`` scoreboard date param — what
    the slate fetch passes so the source returns THIS day's games, not whatever
    day it would default to."""
    return slate_day(now_epoch).replace("-", "")


def game_central_day(game_datetime) -> str | None:
    """A game's Central calendar date (``YYYY-MM-DD``) from its ISO start time,
    or None when absent/unparseable (the caller then treats the day as unknown
    and leans on the live-state test)."""
    if not game_datetime:
        return None
    from datetime import datetime
    s = str(game_datetime).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        from datetime import timezone
        dt = dt.replace(tzinfo=timezone.utc)
    return to_central(dt).date().isoformat()


def in_window(game: dict, *, today_iso: str, state_of) -> bool:
    """Whether one game belongs in the current-day board window: it's one of
    today's games (any state — scheduled, live, or a final earlier today), or
    it's still LIVE (a start that spilled past midnight). A finished game from a
    prior day, or a stale prior-day scheduled leftover, ages out."""
    day = game_central_day((game or {}).get("game_datetime"))
    if day == today_iso:
        return True
    return str(state_of(game)) == LIVE


def window(games, *, today_iso: str, state_of) -> list:
    """The current-day board window over ``games`` — today's games plus any
    still-live spillover, prior-day finals aged out. Order-preserving; pure."""
    return [g for g in (games or [])
            if in_window(g, today_iso=today_iso, state_of=state_of)]
