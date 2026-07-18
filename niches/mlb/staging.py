"""Stage a game's published angles: final vs preliminary — and what's still pending.

Single responsibility: decide, per gate-passed angle card + the game's cast-
resolution state, whether the angle is publishable EARLY as a *preliminary* call
(honestly marked) or is a *final* call, and enumerate the caveats a preliminary
angle still carries. Pure — no I/O, no prop math; the niche applies it at its
publication point and the ``output_feed`` contract carries stage/pending/caveat
through to the consumer.

The rule is data-driven, not cosmetic: only a bet type whose inputs need NO
confirmed lineup may go out preliminary. Today that is exactly the pitcher-
strikeout angle — built entirely from the probable starter plus workload /
rolling form / Statcast / umpire, none of which depends on the posted lineup. It
is the SAME good data and the SAME angle; publishing it preliminary is a timing
decision, not a quality one, and it matures IN PLACE to ``final`` (same
``angle_id``) once the lineup confirms. Every lineup-dependent type (all batter
props) is held back until the lineup posts — we never fabricate an early read for
a hitter who may not even be starting.
"""

from __future__ import annotations

from niches.mlb.labels import PITCHER_PROP_TYPES
from props_core.firm import PENDING_MARKET_LINE, is_firm

FINAL = "final"
PRELIMINARY = "preliminary"

# The plain-language caveat that rides with a preliminary angle so the consumer
# can render "why this is an early call" without inventing wording per-site.
PRELIMINARY_CAVEAT = (
    "Preliminary — built from the confirmed probable starter before lineups "
    "post. The call stands; the projection may refine slightly once the "
    "opposing lineup is set. Matures in place; you keep the same angle.")


def preliminary_eligible(market_type) -> bool:
    """Whether an angle of this bet type is fully-formed BEFORE lineups post —
    i.e. its model needs no confirmed lineup. Today that is exactly the pitcher
    props (built from the probable starter); every batter prop is lineup-gated,
    so it is never eligible for an early call."""
    return str(market_type or "") in PITCHER_PROP_TYPES


def _pending_reasons(card: dict) -> list[str]:
    """What a still-preliminary angle is honestly waiting on, so the consumer can
    show exactly what may still move."""
    pending = ["confirmed_lineup"]   # opposing lineup may refine the projection
    if card.get("market_verdict") is None:
        pending.append("market_line")   # no consensus line priced onto it yet
    return pending


def stage_card(card: dict, *, final: bool) -> tuple[str, list[str]]:
    """Stage one card: ``(stage, pending)``. ``final`` is the publish decision
    (lineups confirmed, or first pitch imminent so this is the last call) —
    but a card only STAGES final once it is also FIRM (a market line calibrated
    it): ``stage == "final"`` means the same thing in every sport, a real
    priced call. A lineup-confirmed but still-unpriced card stays an honest
    ``preliminary`` pending its market line, until a line firms it in place or
    the firm-up cutoff voids it — never a "final" wearing a null price."""
    if final:
        if is_firm(card):
            return FINAL, []
        return PRELIMINARY, [PENDING_MARKET_LINE]
    return PRELIMINARY, _pending_reasons(card)


def stage_cards(cards, *, final: bool) -> list[tuple[dict, str, list[str]]]:
    """Stage a game's gate-passed cards for publication as
    ``[(card, stage, pending), ...]``.

    * ``final`` (lineups confirmed / last call) → each FIRM card is ``final``;
      a still-unpriced card stays ``preliminary`` pending only its market line.
    * not final (the early window) → only ``preliminary_eligible`` cards survive,
      each ``preliminary`` with its pending caveats; lineup-dependent cards are
      held back entirely until the lineup posts (no early read is fabricated for
      a hitter whose participation isn't yet known — before lineups they aren't
      even built, this is the belt-and-suspenders guard).
    """
    staged: list[tuple[dict, str, list[str]]] = []
    for card in cards or []:
        if final:
            staged.append((card, *stage_card(card, final=True)))
        elif preliminary_eligible(card.get("market_type")):
            staged.append((card, PRELIMINARY, _pending_reasons(card)))
    return staged
