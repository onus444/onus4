"""Stage basketball angles: preliminary until PRICED and availability-confirmed.

Single responsibility: basketball's timing rule for the shared publisher. An
angle is the real, FINAL call once two things hold:

  1. it is FIRM — a market line priced it (``calibrated_prob`` set; the honest
     win %, grade, odds and pick'em tier only exist once a line anchored the
     model). Until then the card is an "early read" from ``model_prob`` alone.
  2. availability isn't against it — there is no lineup card in basketball, so
     the gate is the injury/rotation report. A player still listed
     ``questionable`` stays an honest caveat (preliminary) even once priced.

The line arriving is what flips an angle preliminary→final (requirement: "when a
line arrives, firm it"): angles publish EARLY as ``preliminary`` (pending a
market line and/or the availability report) and mature to ``final`` in place —
under their stable ``angle_id`` — on the scan where a line prices them. An angle
that never gets a line stays an early read until the firm-or-drop deadline pulls
it (``props_core.firm_deadline``); it is never silently promoted to a final call
with ``calibrated_prob`` null.

Pure classification over cards; the publisher owns persistence, and the niche
owns the deadline/drop action.
"""

from __future__ import annotations

from props_core.firm import PENDING_MARKET_LINE, is_firm

FINAL = "final"
PRELIMINARY = "preliminary"

# What a preliminary basketball angle is honestly waiting on.
PENDING_AVAILABILITY = "availability_confirmed"

PRELIMINARY_CAVEAT = (
    "Early call — a market line hasn't priced this yet and/or availability "
    "(injury report / rotation) isn't confirmed; it firms up near tip-off.")


def stage_cards(cards: list, final: bool = True) -> list[tuple]:
    """``[(card, stage, pending)]`` for the publisher's ``stage_fn`` seam. A card
    is ``final`` once it's FIRM (a market line calibrated it) and its player
    isn't still ``questionable`` — the line arriving is the firm trigger, not the
    clock. Otherwise it's a ``preliminary`` early read, its ``pending`` naming
    exactly what it waits on (a market line, availability, or both), so the
    site's "line firming up" is always shown for a true reason. ``final`` is
    accepted for the uniform stager signature but does not gate firmness."""
    out = []
    for card in cards or []:
        firm = is_firm(card)
        questionable = str(card.get("availability") or "active") == "questionable"
        if firm and not questionable:
            out.append((card, FINAL, []))
        else:
            out.append((card, PRELIMINARY, _pending(firm, questionable)))
    return out


def _pending(firm: bool, questionable: bool) -> list:
    """The honest reasons an angle is still preliminary: waiting on a market
    line (not firm) and/or on the availability report (player still flagged
    questionable)."""
    pending = []
    if not firm:
        pending.append(PENDING_MARKET_LINE)
    if questionable:
        pending.append(PENDING_AVAILABILITY)
    return pending
