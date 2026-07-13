"""Stage basketball angles: preliminary until availability confirms.

Single responsibility: basketball's timing rule for the shared publisher. There
is no lineup card in basketball — the gate is the injury/availability report,
which firms up in the last hours before tip. So angles publish EARLY as
``preliminary`` (pending availability confirmation) and mature to ``final`` on
the near-tip publish, exactly the MLB preliminary→final lifecycle with a
different pending reason. A ``questionable`` player's angle stays preliminary
even at the final pass unless the report has cleared them — an honest caveat,
never a silent risk.

Pure classification over cards; the publisher owns persistence.
"""

from __future__ import annotations

FINAL = "final"
PRELIMINARY = "preliminary"

# What a preliminary basketball angle is honestly waiting on.
PENDING_AVAILABILITY = "availability_confirmed"

PRELIMINARY_CAVEAT = (
    "Early call — availability (injury report / rotation) not confirmed yet; "
    "this angle firms up near tip-off.")


def stage_cards(cards: list, final: bool = True) -> list[tuple]:
    """``[(card, stage, pending)]`` for the publisher's ``stage_fn`` seam.
    Not final → everything is a preliminary call pending availability. Final →
    active players publish final; a still-``questionable`` player stays
    honestly preliminary."""
    out = []
    for card in cards or []:
        if not final:
            out.append((card, PRELIMINARY, [PENDING_AVAILABILITY]))
        elif str(card.get("availability") or "active") == "questionable":
            out.append((card, PRELIMINARY, [PENDING_AVAILABILITY]))
        else:
            out.append((card, FINAL, []))
    return out
