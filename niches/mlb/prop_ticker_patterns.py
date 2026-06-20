"""Deterministic player-prop ticker shapes — parse the known series with no LLM.

Single responsibility: recognise the Kalshi MLB single-game PLAYER-PROP series
whose shape is confirmed from the live catalog, and pull the player + line from
the market's text fields, so a brand-new market in a KNOWN series parses for free
instead of spending an LLM credit on the learner. Unknown series still fall
through to ``MLBPropLearner``.

Confirmed daily series + subtitle format (verified against the live catalog via
``scripts/diagnose_mlb_prop_tickers.py``): the subtitle is ``"Player Name: N+"``
— an *at-least-N* line, not an over/under half-line. So we stamp
``threshold_mode='at_least'`` and the models price ``P(X >= N)``.

    KXMLBKS   strikeouts   "Ian Seymour: 9+"        -> player_strikeouts
    KXMLBHR   home runs    "Esteury Ruiz: 1+"       -> player_home_run
    KXMLBHIT  hits         "Michael Harris: 2+"     -> player_hits
    KXMLBTB   total bases  "Esteury Ruiz: 4+"       -> player_total_bases
    KXMLBHRR  H+R+RBI      "Esteury Ruiz: 5+"       -> player_hits_runs_rbis

Pure string work — no network, no prediction math. Fail-loud (``parse_incomplete``)
when a required field is missing rather than emitting a half-parsed prop.
"""

from __future__ import annotations

import re
from typing import Optional

from niches.mlb.prop_interpreter import field_value
from niches.mlb.ticker_parser import parse_prop_ticker_context

# Series prefix -> modeled market_type. Confirmed from the live Kalshi catalog.
# The historic single-letter-different guesses (KXMLBHITS / KXMLBSO) are kept as
# aliases so a catalog rename doesn't silently drop a series.
_KNOWN_PROP_PREFIXES = {
    "KXMLBKS": "player_strikeouts",
    "KXMLBSO": "player_strikeouts",          # alias
    "KXMLBHR": "player_home_run",
    "KXMLBHIT": "player_hits",
    "KXMLBHITS": "player_hits",              # alias
    "KXMLBTB": "player_total_bases",
    "KXMLBHRR": "player_hits_runs_rbis",
}

_NUM = re.compile(r"(\d+(?:\.\d+)?)")
# "Player Name: N+"  ->  player + integer line. Tolerates a missing '+' and
# surrounding whitespace; the player half is everything before the colon.
_PLAYER_LINE = re.compile(r"^\s*(?P<player>.+?)\s*:\s*(?P<n>\d+)\s*\+?\s*$")


def known_prop_prefixes() -> set[str]:
    """The series prefixes this deterministic parser covers (allowlist size for
    the discovery coverage report)."""
    return set(_KNOWN_PROP_PREFIXES)


def market_type_for_series(series_prefix: str) -> Optional[str]:
    """The modeled market_type for a series prefix, or None when unknown. Lets
    discovery seed its SERIES_ALLOWLIST from the same single source of truth."""
    return _KNOWN_PROP_PREFIXES.get((series_prefix or "").strip().upper())


def parse_known_prop(market: dict) -> Optional[dict]:
    """Structured prop metadata for a market in a KNOWN prop series, or None when
    the series prefix isn't recognised (caller then tries the LLM learner).

    Always stamps ``matched_by='deterministic_prop'`` and, for the parsed line,
    ``threshold`` (the N) + ``threshold_mode='at_least'`` (the Kalshi ``N+``
    convention). Missing fields => ``parse_incomplete=True`` with ``parse_missing``
    so discovery_audit surfaces it instead of the prop vanishing."""
    prefix = _prefix(market)
    market_type = _KNOWN_PROP_PREFIXES.get(prefix)
    if market_type is None:
        return None

    player, line = _parse_player_line(market)
    meta: dict = {
        "market_type": market_type,
        "matched_by": "deterministic_prop",
        "series": prefix,
    }
    # Game context straight from the ticker (date, UTC start, both teams, which
    # side the player is on) — resolves the exact game + doubleheader before
    # lineups post, so prop_game / game_disambiguation never abstain for lack of
    # a date. Team short codes are resolved to ids downstream by discovery._enrich.
    ticker = market.get("ticker") or market.get("market_id") or ""
    meta.update(parse_prop_ticker_context(ticker))

    missing: list[str] = []
    if player:
        meta["subject_player"] = player
        meta["subject_player_name"] = player
    else:
        missing.append("player")

    if line is not None:
        meta["threshold"] = float(line)
        meta["threshold_mode"] = "at_least"   # Kalshi quotes "N+", not a line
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


def _parse_player_line(market: dict):
    """``(player, n)`` from the ``"Player: N+"`` subtitle/title, or ``(name|None,
    None)`` when the line can't be read."""
    for field in ("subtitle", "title"):
        val = field_value(market, field).strip()
        if not val:
            continue
        m = _PLAYER_LINE.match(val)
        if m:
            return m.group("player").strip(), int(m.group("n"))
    # No "Player: N+" shape — keep a clean player name if the subtitle is just a
    # name (no digits), so discovery_audit can flag the missing line.
    sub = field_value(market, "subtitle").strip()
    if sub and not _NUM.search(sub):
        return sub, None
    return (sub or None), None
