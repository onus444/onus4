"""Jinja display filters. Times go through ``core.timefmt`` (Central, the
operator's zone) — the dashboard never invents its own time formatter. Inputs
arrive as either ledger epoch floats or memory ISO-UTC strings; these helpers
accept both and degrade to a dash on anything unparseable."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from core.timefmt import fmt_central, fmt_relative, from_epoch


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


def kalshi_market_url(market_id: str, series_ticker: Optional[str] = None,
                      event_ticker: Optional[str] = None) -> Optional[str]:
    """Build a Kalshi-hosted market URL from the ticker parts.

    Kalshi market pages live at
    ``https://kalshi.com/markets/{series}/{event}`` (lowercased). Falls back to
    deriving the event_ticker from the market_id when it isn't supplied — the
    convention is ``{event_ticker}-{SUBJECT}``, so we strip the trailing subject
    after the final dash. Returns None when we can't construct a confident URL
    (missing series_ticker, or an unknown ticker format). This is the ONLY place
    the URL scheme is encoded — if Kalshi changes it, only this function changes.
    """
    if not series_ticker:
        return None
    if not event_ticker:
        if not market_id or "-" not in market_id:
            return None
        # Strip the trailing subject part (uppercase short code after the final
        # dash). e.g. KXTITLEDTUESDAY-26JUN16-WSO -> KXTITLEDTUESDAY-26JUN16
        event_ticker = market_id.rsplit("-", 1)[0]
    return (f"https://kalshi.com/markets/"
            f"{series_ticker.lower()}/{event_ticker.lower()}")


FILTERS = {
    "central": central,
    "relative": relative,
    "money": money,
    "signed_money": signed_money,
    "prob": prob,
    "pct": pct,
    "num": num,
}
