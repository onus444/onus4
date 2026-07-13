"""Prop line/call text — the generic threshold-to-words rules.

Single responsibility: render a count-prop line ('2+ total bases', 'over 5.5
strikeouts') and OUR side-aware call on it ('under 5.5 strikeouts') from the
threshold semantics alone. The stat NOUN is passed in by each sport's labels
module — nothing here knows a sport.
"""

from __future__ import annotations

import math


def prop_line_clear(threshold, threshold_mode) -> int | None:
    """The smallest WHOLE count that satisfies an at-least line — the number the
    book really means. THE single rule: 'at least 1.5' clears at 2, not the
    truncated 1. None when there's no threshold. Over/under lines have no integer
    clear point (they're quoted as the half-line itself)."""
    if threshold is None:
        return None
    return math.ceil(float(threshold))


def prop_line_label(threshold, threshold_mode, stat: str = "") -> str:
    """A prop line rendered exactly as it should be read everywhere — '2+ total
    bases', 'over 5.5 strikeouts' — with the at-least ceiling applied so the
    displayed line always matches the line the model evaluated. The single source
    of truth for line text on cards, the board, and the report card.

    NOTE: this is the MARKET line, side-agnostic — it names the over/at-least
    event, not our lean. Any surface stating what WE called must go through
    ``prop_call_label`` (side-aware) instead, or a fade reads as an over."""
    stat = (stat or "").strip()
    if threshold is None:
        return stat or "the line"
    if (threshold_mode or "over") == "at_least":
        return f"{prop_line_clear(threshold, threshold_mode)}+ {stat}".strip()
    return f"over {float(threshold):g} {stat}".strip()


def prop_call_label(side, threshold, threshold_mode, stat: str = "") -> str:
    """OUR call on a prop line, side-aware — the text any public surface must use
    when stating what the system picked. A YES (back) lean reads as the line
    itself ('over 5.5 strikeouts', '2+ total bases'); a NO (fade/under) lean
    reads as the under ('under 5.5 strikeouts', 'under 2 total bases'). This is
    the formatter that keeps a fade from ever being presented as an over."""
    if str(side or "").upper() not in ("NO", "UNDER"):
        return prop_line_label(threshold, threshold_mode, stat)
    stat = (stat or "").strip()
    if threshold is None:
        return f"under {stat}".strip() if stat else "the under"
    if (threshold_mode or "over") == "at_least":
        clear = prop_line_clear(threshold, threshold_mode)
        return f"under {clear} {stat}".strip()
    return f"under {float(threshold):g} {stat}".strip()
