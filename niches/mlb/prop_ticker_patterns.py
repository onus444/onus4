"""Deterministic player-prop ticker shapes — parse the known series with no LLM.

Single responsibility: recognise the handful of Kalshi MLB player-prop series
whose shape is already known (home-run / hits / strikeouts) straight from the
series prefix, and pull the player + line from the market's text fields, so a
brand-new market in a KNOWN series parses for free instead of spending an LLM
credit on the learner. Unknown series still fall through to ``MLBPropLearner``.

This is intentionally conservative: it only fires for prefixes we have evidence
for, and it stamps ``parse_incomplete`` (fail-loud) when a required field is
missing rather than silently emitting a half-parsed prop. Pure string work — no
network, no prediction math.
"""

from __future__ import annotations

import re
from typing import Optional

from niches.mlb.prop_interpreter import field_value

# Series prefix → modeled market_type. Seeded from the prefixes that appear in
# the test catalog + the niche's own ticker conventions. Adding a confirmed live
# series is one entry here; an unconfirmed one stays out so the LLM learner (which
# caches its verdict) remains the authority for shapes we haven't verified.
_KNOWN_PROP_PREFIXES = {
    "KXMLBHR": "player_home_run",
    "KXMLBHOMERUN": "player_home_run",
    "KXMLBHITS": "player_hits",
    "KXMLBSO": "player_strikeouts",
    "KXMLBPITCHK": "player_strikeouts",
    "KXMLBSTRIKEOUTS": "player_strikeouts",
    "KXMLBKS": "player_strikeouts",
}

_OVER_UNDER = ("player_hits", "player_strikeouts")
_NUM = re.compile(r"(\d+(?:\.\d+)?)")


def known_prop_prefixes() -> set[str]:
    """The series prefixes this deterministic parser covers (allowlist size for
    the discovery coverage report)."""
    return set(_KNOWN_PROP_PREFIXES)


def parse_known_prop(market: dict) -> Optional[dict]:
    """Structured prop metadata for a market in a KNOWN prop series, or None when
    the series prefix isn't one we recognise (caller then tries the LLM learner).

    Always stamps ``matched_by='deterministic_prop'``. When a required field
    can't be extracted, returns the metadata anyway with ``parse_incomplete=True``
    and ``parse_missing`` naming the gap — fail-loud so discovery_audit surfaces
    it instead of the prop vanishing."""
    prefix = _prefix(market)
    market_type = _KNOWN_PROP_PREFIXES.get(prefix)
    if market_type is None:
        return None

    player = _extract_player(market)
    meta: dict = {
        "market_type": market_type,
        "matched_by": "deterministic_prop",
        "series": prefix,
    }
    missing: list[str] = []
    if player:
        meta["subject_player"] = player
        meta["subject_player_name"] = player
    else:
        missing.append("player")

    if market_type in _OVER_UNDER:
        line = _extract_line(market)
        if line is not None:
            meta["threshold"] = line
        else:
            missing.append("threshold")

    if missing:
        meta["parse_incomplete"] = True
        meta["parse_missing"] = missing
    return meta


def _prefix(market: dict) -> str:
    series = (market.get("series_ticker") or "").strip().upper()
    if series:
        return series
    ticker = (market.get("ticker") or market.get("market_id") or "").strip()
    return ticker.split("-")[0].upper() if ticker else ""


def _extract_player(market: dict) -> Optional[str]:
    """The player name from the subtitle (verbatim) or title, or None."""
    for field in ("subtitle", "title"):
        val = field_value(market, field).strip()
        if not val:
            continue
        # A clean subtitle is usually exactly the player's name.
        if field == "subtitle" and not _NUM.search(val):
            return val
    sub = field_value(market, "subtitle").strip()
    return sub or None


def _extract_line(market: dict) -> Optional[float]:
    # Only human-text fields — the ticker carries a date (26JUN19) and team codes
    # that would be misread as the line. The over/under number lives in the
    # title/subtitle ("over 6.5 strikeouts").
    for field in ("subtitle", "title"):
        m = _NUM.search(field_value(market, field))
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                continue
    return None
