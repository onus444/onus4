"""Schedule context — rest, back-to-backs, and road trips from the slate.

Single responsibility: turn the recent slates the engine already fetches (no
new API) into each team's scheduling situation tonight — days of rest, second
night of a back-to-back, three-games-in-four-nights, current road-trip length —
and one bounded production factor. The WNBA's compressed schedule makes this a
measurable, documented situational edge the v1 model ignored entirely.

Pure math over game records; the niche assembles the recent-slates window.
Unknown schedule → neutral 1.0, never a guessed penalty.
"""

from __future__ import annotations

from datetime import date as _date

from niches.basketball.stat_env import norm_team

# Bounded production nudges (multiplicative, combined then clamped).
_B2B = 0.97                 # second night of a back-to-back
_THREE_IN_FOUR = 0.975      # third game in four nights
_LONG_ROAD = 0.99           # 3+ consecutive road games
_WELL_RESTED = 1.01         # 3+ days off
_FACTOR_LO, _FACTOR_HI = 0.94, 1.03


def team_schedule(dated_slates: list[tuple[str, list]]) -> dict:
    """{normalized team name: [(date_iso, was_home), ...] newest-first} from a
    window of (date_iso, slate_games) pairs — the raw schedule book."""
    book: dict = {}
    for date_iso, games in dated_slates or []:
        for g in games or []:
            for side, was_home in (("home_team", True), ("away_team", False)):
                name = norm_team(g.get(side))
                if name:
                    book.setdefault(name, []).append((date_iso, was_home))
    for name in book:
        book[name].sort(key=lambda p: p[0], reverse=True)
    return book


def rest_context(book: dict, team_name, today_iso: str,
                 today_home: bool | None = None) -> dict:
    """Tonight's scheduling read for one team: ``{days_rest, b2b,
    three_in_four, road_trip}``. ``days_rest`` is None when the team has no
    recent game in the book (early season / unknown)."""
    games = [(d, h) for d, h in (book or {}).get(norm_team(team_name), [])
             if d < today_iso]
    if not games:
        return {"days_rest": None, "b2b": False, "three_in_four": False,
                "road_trip": 0}
    days_rest = _days_between(games[0][0], today_iso)
    in_four = sum(1 for d, _ in games
                  if (_days_between(d, today_iso) or 99) <= 3)
    road_trip = 0
    if today_home is False:
        for _, was_home in games:
            if was_home:
                break
            road_trip += 1
        road_trip += 1                       # tonight's road game itself
    return {"days_rest": days_rest, "b2b": days_rest == 1,
            "three_in_four": in_four >= 2, "road_trip": road_trip}


def rest_factor(ctx: dict | None) -> float:
    """The bounded production multiplier a team's scheduling situation earns.
    Fatigue signals multiply (a road back-to-back is worse than either alone);
    genuine rest nudges up. Neutral on an unknown schedule."""
    if not ctx or ctx.get("days_rest") is None:
        return 1.0
    f = 1.0
    if ctx.get("b2b"):
        f *= _B2B
    if ctx.get("three_in_four"):
        f *= _THREE_IN_FOUR
    if int(ctx.get("road_trip") or 0) >= 3:
        f *= _LONG_ROAD
    if not ctx.get("b2b") and not ctx.get("three_in_four") \
            and int(ctx["days_rest"]) >= 3:
        f *= _WELL_RESTED
    return round(max(_FACTOR_LO, min(_FACTOR_HI, f)), 4)


def _days_between(earlier_iso: str, later_iso: str) -> int | None:
    try:
        return (_date.fromisoformat(later_iso[:10])
                - _date.fromisoformat(earlier_iso[:10])).days
    except (ValueError, TypeError):
        return None
