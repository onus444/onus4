"""Firm-or-drop: past the deadline, an un-priced angle is not a real angle.

Single responsibility: enforce one rule at publish time — by a set point before
tip-off (when the injury report finalizes and the book's lines are up), every
angle must be EITHER firmed (a market line priced it — see ``props_core.firm``)
OR withheld. Before that deadline both an early read and a firmed call are fine
to publish; at/after it, only firmed calls survive and the rest are dropped, so
nothing sits "line firming up, forever" in front of a buyer at tip.

Pure partition over already-stamped cards: it decides WHICH cards may publish
and which must be dropped. It does not serialize the feed, does not talk to the
book, and knows nothing MLB- or WNBA-specific — the caller supplies the one
timing fact (has the deadline passed for this game?) and does the actual
publish/invalidate. Mirrors how the staging rule stays a pure classifier the
publisher drives.
"""

from __future__ import annotations

from props_core.firm import is_firm

# Why a card was dropped — the honest reason a still-un-priced angle is pulled
# at the deadline (surfaced to the buyer via the existing invalidate path).
DROP_UNFIRMED = "no market line by the firm deadline — withheld (early read only)"


def firm_or_drop(cards: list, *, deadline_passed: bool,
                 is_firm_fn=is_firm) -> tuple[list, list]:
    """Partition ``cards`` into ``(keep, drop)`` for the firm-or-drop deadline.

      * deadline NOT passed → keep everything, drop nothing (early reads and
        firmed calls both publish; an early read still has time to firm).
      * deadline passed → keep only the firmed cards; every un-firmed card is
        dropped (never published, or invalidated if already live) so no
        "preliminary, uncalibrated" angle is left in front of a buyer at tip.

    Pure and order-preserving; the caller owns the actual publish and the
    invalidation of any dropped card that was already published."""
    if not deadline_passed:
        return list(cards or []), []
    keep, drop = [], []
    for card in cards or []:
        (keep if is_firm_fn(card) else drop).append(card)
    return keep, drop
