"""Jinja display filters. Times go through ``core.timefmt`` (Central, the
operator's zone) — the dashboard never invents its own time formatter. Inputs
arrive as either ledger epoch floats or memory ISO-UTC strings; these helpers
accept both and degrade to a dash on anything unparseable."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from core.timefmt import fmt_central, fmt_relative, from_epoch
# The Kalshi URL scheme lives in one place (venues.kalshi_links); re-exported
# here so existing dashboard imports of ``kalshi_market_url`` keep working.
from venues.kalshi_links import kalshi_market_url  # noqa: F401


def _to_dt(value) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return from_epoch(float(value))
    s = str(value).strip()
    try:                                   # epoch stored as a string
        return from_epoch(float(s))
    except (ValueError, TypeError):
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def central(value) -> str:
    dt = _to_dt(value)
    return fmt_central(dt) if dt else "—"


def relative(value) -> str:
    dt = _to_dt(value)
    return fmt_relative(dt) if dt else "—"


def money(value, decimals: int = 2) -> str:
    try:
        return f"${float(value):,.{decimals}f}"
    except (TypeError, ValueError):
        return "—"


def signed_money(value) -> str:
    try:
        return f"{'+' if float(value) >= 0 else '-'}${abs(float(value)):,.2f}"
    except (TypeError, ValueError):
        return "—"


def prob(value) -> str:
    try:
        return f"{float(value):.3f}"
    except (TypeError, ValueError):
        return "—"


def pct(value) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def num(value) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "—"


FILTERS = {
    "central": central,
    "relative": relative,
    "money": money,
    "signed_money": signed_money,
    "prob": prob,
    "pct": pct,
    "num": num,
}
