"""Steam — respect what the market did AFTER we published.

Single responsibility: turn the pre-tip line move (the market's event
probability when we first published vs now — the signal ``line_move`` already
persists but nothing acted on) into an honest demotion: when the market moved
AGAINST our side by a real margin, the sharps disagree with the call harder
than they did when we made it, so the angle no longer deserves top billing —
its grade caps at ``solid``, its pick'em tier caps at ``good``, and the card
says why. Steam WITH us (or no read) changes nothing: absence of evidence is
not a demotion.

Pure functions over already-stamped cards; the niche supplies the prior
market probabilities from its own published rows. No I/O, no sport knowledge.
"""

from __future__ import annotations

# The market must move at least this much (event-probability points) against
# our side before it dampens anything — under it is book noise, not steam.
DEFAULT_THRESHOLD = 0.03

STEAM_REASON = ("market moved against this side after our early call — "
                "demoted from top billing")

# The demotion map: never below these, never touching an already-lower tier.
_GRADE_CAP = {"prime": "solid"}
_PICKEM_CAP = {"top": "good"}


def steam_move(side, prior_event_prob, current_event_prob) -> float | None:
    """The signed pre-tip move oriented to OUR side (positive = the market
    came TOWARD the call, negative = it moved against us) — the same
    orientation as the persisted ``line_move``. None when either read lacked
    a price."""
    if prior_event_prob is None or current_event_prob is None:
        return None
    try:
        delta = float(current_event_prob) - float(prior_event_prob)
    except (TypeError, ValueError):
        return None
    if str(side or "").upper() in ("NO", "UNDER"):
        delta = -delta
    return round(delta, 4)


def apply_steam_gate(cards: list, prior_probs: dict,
                     threshold: float = DEFAULT_THRESHOLD) -> int:
    """Dampen (in place) every card whose market moved against it by at least
    ``threshold`` since the prior publish. ``prior_probs`` maps ``(player,
    market_type) -> the market's event probability at the earlier publish``
    (the niche reads it off its own published rows). Each dampened card gets
    ``steam_move`` stamped, its grade/pick'em capped, and the honest reason
    appended. Returns how many cards were dampened."""
    n = 0
    for card in cards or []:
        prior = (prior_probs or {}).get((card.get("player"),
                                         card.get("market_type")))
        current = (card.get("evidence") or {}).get("market_prob",
                                                   card.get("market_prob"))
        move = steam_move(card.get("side"), prior, current)
        if move is None:
            continue
        card["steam_move"] = move
        if move > -float(threshold):
            continue                        # with us / noise — never a demotion
        if card.get("grade") in _GRADE_CAP:
            card["grade"] = _GRADE_CAP[card["grade"]]
        if card.get("pickem_tier") in _PICKEM_CAP:
            card["pickem_tier"] = _PICKEM_CAP[card["pickem_tier"]]
        reasons = card.setdefault("reasons", [])
        if STEAM_REASON not in reasons:
            reasons.append(STEAM_REASON)
        n += 1
    return n
