"""Deterministic player-prop metadata extraction from a learned ticker pattern.

Single responsibility: given a Kalshi market dict and the pattern that
``MLBPropLearner`` already learned for its series, pull out structured prop
metadata (market type, player, optional over/under line, optional opponent and
date) with ZERO LLM cost. This is the "parse it deterministically forever" half
of the self-learning ticker capability: the learner runs the AI once per new
series shape, this code runs on every market after.

Holds no network calls and no prediction math — pure string work over the dict
the catalog already returned, mirroring ``ticker_parser`` for team bets.
"""

from __future__ import annotations

import re
from typing import Optional

_NUM = re.compile(r"(\d+(?:\.\d+)?)")
# Tokens that are never part of a player's name — stripped in substring mode.
_NOISE = re.compile(
    r"\b(will|does|to|hit|hits|a|an|home|run|homerun|hr|over|under|total|"
    r"vs\.?|versus|against|on|the|record|or|more|of)\b", re.IGNORECASE)


def field_value(market: dict, name: Optional[str]) -> str:
    """The raw text of a named Kalshi field (title/subtitle/ticker)."""
    if name == "subtitle":
        return str(market.get("subtitle") or market.get("yes_sub_title") or "")
    if name == "title":
        return str(market.get("title") or "")
    if name in ("ticker", "market_id"):
        return str(market.get("ticker") or market.get("market_id") or "")
    return ""


def _clean_name(text: str) -> str:
    """Best-effort player name from a noisy prop phrase (substring mode)."""
    text = _NUM.sub(" ", text or "")
    text = _NOISE.sub(" ", text)
    # Collapse whitespace and trailing punctuation.
    return re.sub(r"\s+", " ", text).strip(" ?.-")


def _extract_player(market: dict, template: dict) -> Optional[str]:
    field = template.get("player_field") or "subtitle"
    mode = template.get("player_mode") or "verbatim"
    raw = field_value(market, field)
    if not raw:
        # Fall back across the obvious human-text fields so a slightly different
        # market still yields a name rather than abstaining outright.
        raw = field_value(market, "subtitle") or field_value(market, "title")
    if not raw:
        return None
    name = raw.strip() if mode == "verbatim" else _clean_name(raw)
    return name or None


# Prop market types that carry an over/under numeric line (vs yes/no home run).
_OVER_UNDER_MARKETS = ("player_hits", "player_strikeouts")


def _extract_line(market: dict, template: dict) -> Optional[float]:
    """The numeric over/under line for a hits or strikeouts prop, or None."""
    for field in (template.get("line_field"), "subtitle", "title"):
        if not field:
            continue
        m = _NUM.search(field_value(market, field))
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                continue
    return None


def interpret(market: dict, pattern: dict) -> Optional[dict]:
    """Structured prop metadata for ``market`` using a learned ``pattern``
    (``{market_type, template}``), or None when the pattern can't be applied.

    Returns the same key vocabulary the learner emits so discovery, labels, and
    the models treat learned-once and learned-just-now markets identically."""
    if not pattern:
        return None
    market_type = pattern.get("market_type")
    if not market_type:
        return None
    template = pattern.get("template") or {}
    player = _extract_player(market, template)
    if not player:
        return None
    meta: dict = {
        "market_type": market_type,
        "subject_player": player,
        "subject_player_name": player,
        "matched_by": "learned_pattern",
        "series": (market.get("series_ticker") or "").upper(),
    }
    if market_type in _OVER_UNDER_MARKETS:
        line = _extract_line(market, template)
        if line is not None:
            meta["threshold"] = line
        else:
            # Fail loud: an over/under prop with no extractable line is a parse
            # gap, not a silent drop — flag it so discovery_audit surfaces it and
            # the model abstains knowingly rather than on a phantom default.
            meta["parse_incomplete"] = True
            meta["parse_missing"] = ["threshold"]
    return meta
