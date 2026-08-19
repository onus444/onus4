"""When does a game's angle window OPEN — one shared rule.

Single responsibility: turn a game's start time and its sport's delivery lead
into the instant angles become publishable, so the answer is computed in exactly
one place and every surface agrees. The niche supplies its own lead (MLB's
preliminary pitcher window, WNBA's, EPL's) — the arithmetic lives here, not
forked per sport.

Why it exists: the engine already gates delivery on "first pitch is within
``lead`` minutes" (see each niche's delivery window). The site needs to render
the SAME boundary as a time — "angles post at 8:10 AM" instead of an open-ended
"in the oven" — and it must not hardcode the lead, or the two drift apart the
day the config changes.

Pure: no I/O, no config reads, no sport knowledge, no clock.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def opens_at(game_datetime, lead_minutes: float | None) -> str | None:
    """The UTC ISO-8601 instant angles become publishable for a game starting at
    ``game_datetime`` — that is, ``start - lead_minutes``.

    Returns None when the start time is missing/unparseable or no lead is
    configured; a caller must then say nothing rather than guess a time, since a
    wrong "come back at" is worse than an honest silence."""
    if lead_minutes is None:
        return None
    start = _parse(game_datetime)
    if start is None:
        return None
    return (start - timedelta(minutes=float(lead_minutes))) \
        .astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse(value) -> datetime | None:
    """One ISO timestamp as an aware datetime; naive input is read as UTC (the
    same tolerance ``core.slate_window`` applies to feed timestamps)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
