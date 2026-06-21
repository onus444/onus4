"""Time formatting helpers. Internal storage is always UTC; display is always
Central (the operator is in Dallas).

Single responsibility: convert and format time. This module knows nothing about
Discord, niches, markets, or logging configuration — it is a pure utility. The
``America/Chicago`` zone handles CST/CDT (and DST transitions) automatically.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def to_central(dt: datetime) -> datetime:
    """Convert any datetime to Central. Naive datetimes are assumed UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CENTRAL)


def from_epoch(epoch: float) -> datetime:
    """A UTC-aware datetime for a unix timestamp."""
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


def iso_to_epoch(text) -> float | None:
    """A UTC unix timestamp for an ISO-8601 string (e.g. '2026-06-20T16:05:00Z'),
    or None when missing/unparsable. Naive inputs are assumed UTC. Pure utility —
    lets presentation layers turn a stored ISO time into a relative stamp without
    reaching into a niche."""
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def fmt_central(dt: datetime, with_tz: bool = True) -> str:
    """Format for human display: '2026-06-13 02:14:32 AM CDT'."""
    local = to_central(dt)
    if with_tz:
        return local.strftime("%Y-%m-%d %I:%M:%S %p %Z")
    return local.strftime("%Y-%m-%d %I:%M:%S %p")


def fmt_footer(dt: datetime) -> str:
    """Compact Central stamp for embed footers: 'Jun 13 6:14:31 AM CDT'."""
    local = to_central(dt)
    return local.strftime("%b %d %I:%M:%S %p %Z").replace(" 0", " ", 1)


def fmt_clock_central(dt: datetime) -> str:
    """Just the wall-clock time in Central: '7:05 PM CDT'. For today-only cards
    (the daily slate brief) where the date is implied and only the first-pitch
    time matters."""
    local = to_central(dt)
    return local.strftime("%I:%M %p %Z").lstrip("0")


def fmt_relative(dt: datetime) -> str:
    """Central time plus a relative offset:
    'Jun 16 5:00 PM CDT (in 2d 18h)' / 'Jun 13 1:00 AM CDT (3h ago)'."""
    local = to_central(dt)
    stamp = local.strftime("%b %d %I:%M %p %Z").replace(" 0", " ", 1)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = (dt - now_utc()).total_seconds()
    ahead = delta >= 0
    delta = abs(delta)
    if delta >= 86400:
        rel = f"{int(delta // 86400)}d {int(delta % 86400 // 3600)}h"
    elif delta >= 3600:
        rel = f"{int(delta // 3600)}h {int(delta % 3600 // 60)}m"
    else:
        rel = f"{int(delta // 60)}m"
    return f"{stamp} ({'in ' + rel if ahead else rel + ' ago'})"
