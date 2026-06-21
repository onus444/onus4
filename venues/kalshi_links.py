"""Kalshi market URL construction — the ONE place the public URL scheme lives.

Single responsibility: turn ticker parts into a ``https://kalshi.com/markets/...``
link. Both presentation layers (the dashboard and the Discord reporter) import
from here so the scheme is encoded exactly once; if Kalshi changes it, only this
module changes. It holds no niche logic and makes no network calls.
"""

from __future__ import annotations

from typing import Optional


def _series_from(event_ticker: str, market_id: str) -> str:
    """The series ticker is the leading dash-segment of the event (preferred,
    always correct) or, failing that, of the market id."""
    base = event_ticker or market_id or ""
    return base.split("-", 1)[0] if "-" in base else base


def kalshi_market_url(market_id: str, series_ticker: Optional[str] = None,
                      event_ticker: Optional[str] = None) -> Optional[str]:
    """Build a Kalshi-hosted market URL from the ticker parts.

    Kalshi market pages live at ``https://kalshi.com/markets/{series}/{event}``
    (lowercased). Pass the real ``event_ticker`` whenever it is known (the Kalshi
    market object carries it) — it is the only reliable source, because a prop
    market id appends a variable number of subject segments after the event
    (``{SERIES}-{EVENT...}-{SUBJECT}-{N}``) that cannot be stripped by counting
    dashes. When ``event_ticker`` is absent we fall back to stripping a single
    trailing subject token, which is correct for single-subject markets but not
    for multi-segment prop ids — so prefer supplying it. Returns None when there
    is nothing usable to build from.
    """
    series_ticker = (series_ticker or "").strip()
    event_ticker = (event_ticker or "").strip()
    market_id = (market_id or "").strip()
    if not event_ticker:
        if not market_id or "-" not in market_id:
            return None
        event_ticker = market_id.rsplit("-", 1)[0]
    if not series_ticker:
        series_ticker = _series_from(event_ticker, market_id)
    if not series_ticker or not event_ticker:
        return None
    return (f"https://kalshi.com/markets/"
            f"{series_ticker.lower()}/{event_ticker.lower()}")
