"""Stage soccer angles: preliminary until PRICED and the XI is known.

Single responsibility: soccer's timing rule for the shared publisher. An
angle is the real, FINAL call once two things hold:

  1. it is FIRM — a market line priced it (``calibrated_prob`` set). Until
     then the card is an "early read" from ``model_prob`` alone.
  2. availability isn't against it — soccer's gate is the STARTING XI, which
     drops ~an hour before kickoff. A player still carrying a doubt stays an
     honest caveat (preliminary) even once priced, because the difference
     between 90 minutes and 0 is the whole prop.

Identical in shape to basketball's stager (and the same firm predicate), so
the firm-up cutoff, the counts, and the site's confirmed-vs-early split all
behave the same across every sport. Pure classification over cards.
"""

from __future__ import annotations

from props_core.firm import PENDING_MARKET_LINE, is_firm

FINAL = "final"
PRELIMINARY = "preliminary"

# What a preliminary soccer angle is honestly waiting on.
PENDING_XI = "starting_xi"

PRELIMINARY_CAVEAT = (
    "Early call — a market line hasn't priced this yet and/or the starting "
    "XI isn't confirmed; it firms up about an hour before kickoff.")


def stage_cards(cards: list, final: bool = True) -> list[tuple]:
    """``[(card, stage, pending)]`` for the publisher's ``stage_fn`` seam. A
    card is ``final`` once it's FIRM and its player isn't carrying a doubt;
    otherwise it's a ``preliminary`` early read whose ``pending`` names
    exactly what it waits on. ``final`` is accepted for the uniform stager
    signature but does not gate firmness — the line arriving does."""
    out = []
    for card in cards or []:
        firm = is_firm(card)
        doubtful = str(card.get("availability") or "active") == "questionable"
        if firm and not doubtful:
            out.append((card, FINAL, []))
        else:
            out.append((card, PRELIMINARY, _pending(firm, doubtful)))
    return out


def _pending(firm: bool, doubtful: bool) -> list:
    pending = []
    if not firm:
        pending.append(PENDING_MARKET_LINE)
    if doubtful:
        pending.append(PENDING_XI)
    return pending
