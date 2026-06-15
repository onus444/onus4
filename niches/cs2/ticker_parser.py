"""CS2 Kalshi ticker → structured metadata parser.

S2 fix (auditor): some KXCS2GAME markets reached the pipeline with
``subject=""``, ``title=None``, ``market_type="unknown"`` even though the teams
were extractable from the ticker structure. The title-regex path in
``Cs2Discovery.extract_metadata`` only fires when Kalshi populates a
``"Will X win ..."`` title; ticker-only rows (no human title yet, or a headline
Kalshi hasn't formatted) fell through to the ``"unknown"`` metadata blob.

The CS2 ticker format is:

    KXCS2GAME-{YYMMDDHHMM}{TEAM_A_SHORT}{TEAM_B_SHORT}-{WINNING_TEAM}

e.g. ``KXCS2GAME-26JUN150430DXARSTR-DXA``:
  * date   = ``26JUN150430`` (June 15, 2026 at 04:30)
  * teams  = ``DXARSTR`` (concatenated team shortcodes)
  * subject (this market's team) = ``DXA``; opponent is then ``RSTR``.

Map and total-maps tickers follow the same date/teams structure with a market
suffix. The parser is the single source of truth for CS2 ticker metadata so the
niche owns its own ticker format (SRP). When it cannot parse a ticker it returns
``None``; the caller surfaces that (log + ``recent_errors``) instead of silently
defaulting to ``"unknown"``.
"""

from __future__ import annotations

import re

# 26JUN150430 — two-digit year, 3-letter month, then DDHHMM (6 digits).
_DATE = r"\d{2}[A-Z]{3}\d{6}"

KXCS2GAME_PATTERN = re.compile(
    rf"^KXCS2GAME-(?P<date>{_DATE})(?P<teams>[A-Z0-9]+)-(?P<subject>[A-Z0-9]+)$"
)

KXCS2MAP_PATTERN = re.compile(
    rf"^KXCS2MAP-(?P<date>{_DATE})(?P<teams>[A-Z0-9]+)-"
    rf"(?P<map_number>\d+)-(?P<subject>[A-Z0-9]+)$"
)

KXCS2TOTALMAPS_PATTERN = re.compile(
    rf"^KXCS2TOTALMAPS-(?P<date>{_DATE})(?P<teams>[A-Z0-9]+)-"
    rf"(?P<threshold>\d+)$"
)

_PATTERNS = [
    (KXCS2GAME_PATTERN, "match_winner"),
    (KXCS2MAP_PATTERN, "map_winner"),
    (KXCS2TOTALMAPS_PATTERN, "total_maps"),
]


def parse_cs2_ticker(ticker: str) -> dict | None:
    """Parse a CS2 market ticker into structured metadata.

    Returns a dict with ``subject``, ``title``, ``market_type``, ``opponent``
    (when derivable), ``date_code`` and ``raw_teams`` — or ``None`` if the
    ticker matches none of the known CS2 ticker shapes.
    """
    if not ticker:
        return None
    ticker = ticker.strip().upper()
    for pattern, market_type in _PATTERNS:
        match = pattern.match(ticker)
        if not match:
            continue
        groups = match.groupdict()
        subject = groups.get("subject", "") or ""
        teams = groups["teams"]
        # Derive the opponent by removing the subject from the concatenated
        # team codes (e.g. teams="DXARSTR", subject="DXA" → opponent="RSTR").
        if subject and subject in teams:
            opponent = teams.replace(subject, "", 1) or None
        else:
            opponent = None
        return {
            "subject": subject,
            "title": _format_title(market_type, subject, opponent, groups),
            "market_type": market_type,
            "opponent": opponent,
            "date_code": groups["date"],
            "raw_teams": teams,
            "map_number": (int(groups["map_number"])
                           if groups.get("map_number") else None),
            "threshold": groups.get("threshold"),
        }
    return None


def _format_title(market_type: str, subject: str, opponent: str | None,
                  groups: dict) -> str | None:
    opp = opponent or "opponent"
    if market_type == "match_winner":
        return f"Will {subject} win the {subject} vs. {opp} CS2 match?"
    if market_type == "map_winner":
        return (f"Will {subject} win map {groups['map_number']} in the "
                f"{subject} vs. {opp} match?")
    if market_type == "total_maps":
        return f"Will the match go over {groups['threshold']} maps?"
    return None
