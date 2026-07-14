"""Is an angle FIRMED, or still just an early read? — one honest predicate.

Single responsibility: answer whether a published-angle card carries a real,
market-anchored price yet. An angle is "firm" once ``calibrated_prob`` is set —
the model probability re-anchored to the book's line by the shared
``market_shrink`` calibrator. Until then the card still carries ``model_prob``
(the honest "early read" the site shows), but there is no priced call to stand
behind: no grade, no fair/book odds, no pick'em tier.

This is the seam every timing rule keys off (a firmed angle may go final; an
un-firmed one is an early read that must eventually firm OR be dropped — see
``props_core.firm_deadline``). Pure: a dict in, a bool out. No I/O, no sport
knowledge, no pricing math — it only reads the stamp the calibrator already left.
"""

from __future__ import annotations

# The single field whose presence means "a market line priced this angle".
# Kept named here so the firmness rule lives in exactly one place.
FIRM_FIELD = "calibrated_prob"

# What an un-firmed angle is honestly waiting on — the pending token the staging
# rule attaches so the site can say "line firming up" for the right reason.
PENDING_MARKET_LINE = "market_line"


def is_firm(card: dict | None) -> bool:
    """Whether ``card`` carries a real calibrated (market-anchored) probability.
    False for an early read (``model_prob`` only), a bare lean, or None."""
    if not card:
        return False
    return card.get(FIRM_FIELD) is not None
