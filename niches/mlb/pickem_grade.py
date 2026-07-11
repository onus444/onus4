"""Grade an angle as a PICK'EM leg — the probability lens.

Single responsibility: on a pick'em / DFS app (Chalkboard, PrizePicks, Underdog,
Sleeper) every leg pays the SAME fixed multiplier, so the sportsbook price is
irrelevant — the only thing that decides a good leg is how LIKELY our called side
is to hit (the calibrated, market-shrunk probability), tempered by how confident
we are and whether the side's own settled record argues against it.

This is the twin of ``angle_grade`` (the sportsbook price lens): same honest
probability underneath, judged for a different app. A side the sportsbook grade
marks ``pass`` only because the BOOK priced it against us (e.g. a 63% favorite at
-208) is still a strong pick'em leg here — because on a fixed-multiplier app you
never pay that price. The only cross-cutting veto is a PROVEN-negative side (bad
on any app), so this shares ``angle_grade.proven_negative``.

Tiers, against the typical ~58% break-even of a 2-pick (the multiplier bakes in
the house edge, so a leg has to clear it to be +EV):

  * ``top``  — comfortably clears break-even and we're confident: slip material.
  * ``good`` — clears the 2-pick break-even with room.
  * ``thin`` — right around break-even; playable, not a lock.
  * ``skip`` — below break-even, or a proven-negative side.

Pure functions over the calibrated probability other modules stamped — no I/O,
no pricing math, no odds.
"""

from __future__ import annotations

from niches.mlb.angle_grade import proven_negative

TIER_TOP = "top"
TIER_GOOD = "good"
TIER_THIN = "thin"
TIER_SKIP = "skip"

# Probability cutpoints on the calibrated SIDE win probability. ~0.577 is a
# 2-pick's break-even; ``good`` sits just above it, ``top`` comfortably above
# (and safe for a 3-pick), ``thin`` just under to the coin-flip line.
_TOP_P = 0.63
_GOOD_P = 0.57
_THIN_P = 0.50
# ``top`` also needs the model to be genuinely sure of the estimate — a high
# probability we can't stand behind is a ``good``, not a headline lock.
_TOP_CONF = 0.60


def pickem_tier(calibrated_prob, confidence, track_entry: dict | None = None):
    """The pick'em tier for a calibrated SIDE probability, or None when there's
    no honest probability yet (unpriced — the site shows it as 'line pending'
    rather than guessing). A proven-negative side is always ``skip``."""
    if calibrated_prob is None:
        return None
    if proven_negative(track_entry):
        return TIER_SKIP
    try:
        p = float(calibrated_prob)
        c = float(confidence) if confidence is not None else 0.0
    except (TypeError, ValueError):
        return None
    if p >= _TOP_P and c >= _TOP_CONF:
        return TIER_TOP
    if p >= _GOOD_P:
        return TIER_GOOD
    if p >= _THIN_P:
        return TIER_THIN
    return TIER_SKIP


def pickem_call(call_label: str, calibrated_prob, tier: str | None) -> str | None:
    """The one-line pick'em statement the site leads with — plain 'how likely',
    no odds:  ``Javier Assad over 16.5 outs — 66% to hit · top pick``. None when
    there's no probability or label to state."""
    try:
        p = float(calibrated_prob)
    except (TypeError, ValueError):
        return None
    if not 0.0 < p < 1.0 or not call_label:
        return None
    phrase = {TIER_TOP: " · top pick", TIER_GOOD: " · good leg",
              TIER_THIN: " · thin", TIER_SKIP: " · skip"}.get(tier or "", "")
    return f"{call_label} — {p:.0%} to hit{phrase}"


def stamp_pickem(cards: list, track: dict | None) -> None:
    """Annotate cards in place with ``pickem_tier`` + ``pickem_call`` — the same
    in-place pattern as ``angle_grade.stamp_grades`` / ``odds_display.stamp_
    display``. Uses the calibrated SIDE probability stamped by staking; an
    unpriced card is left untouched (no honest 'X% to hit' to claim yet)."""
    from niches.mlb.labels import prop_call_label, prop_stat_noun
    track = track or {}
    for card in cards or []:
        p = card.get("calibrated_prob")
        if p is None:
            continue
        key = (card.get("market_type"), str(card.get("side") or "").upper())
        tier = pickem_tier(p, card.get("confidence"), track.get(key))
        card["pickem_tier"] = tier
        label = "{} {}".format(
            card.get("player") or "",
            prop_call_label(card.get("side"), card.get("line"),
                            card.get("threshold_mode"),
                            prop_stat_noun(card.get("market_type")))).strip()
        card["pickem_call"] = pickem_call(label, p, tier)
