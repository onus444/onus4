"""Expected plate appearances — one place, and honest about when it's assumed.

Single responsibility: answer "how many times will this batter come up
tonight?", and say whether that answer was MEASURED from a posted lineup slot
or ASSUMED from the league-typical starter.

Why it exists. Five batter models each carried the same line::

    pa = float(metadata.get("expected_pa") or DEFAULT_PA_PER_GAME)

which had two problems. The `or` is a truthiness test, so a genuine 0.0 — a
batter we expect not to come up — silently became 4.1. And the substitution
was invisible: nothing downstream could tell a projection built on a confirmed
number-two hitter from one built on a guess.

The policy is deliberate and is NOT to abstain here. Batter props are already
lineup-gated (``staging.preliminary_eligible``), so in the normal case the
lineup has posted and this number is real. The assumption is reachable only in
the narrow window where first pitch is imminent and no lineup ever posted. In
that window we would rather publish a provisional read that gets RETRACTED
when the lineup contradicts it (``lineup_retraction``) than publish nothing —
but per CLAUDE.md RULE 1 corollary 3, the assumption has to be visible while
it stands. That is what ``assumed`` is for: it is stamped on the angle, graded
by the data audit, and available to the site.
"""

from __future__ import annotations

# The league-typical plate appearances for a batter in the middle of an order.
# A shrink-free, narrow-range assumption: the whole 1-9 spread is 3.9-4.8.
DEFAULT_PA_PER_GAME = 4.1


def resolve(metadata: dict | None,
            default: float = DEFAULT_PA_PER_GAME) -> tuple[float, bool]:
    """``(plate_appearances, assumed)`` for one batter prop.

    ``assumed`` is True exactly when no usable ``expected_pa`` was supplied and
    the league-typical figure stood in for it. A real, meaningful **0.0** is
    respected as 0.0 and reported as measured — a batter we expect not to bat
    is information, not a gap."""
    raw = (metadata or {}).get("expected_pa")
    if raw is None:
        return float(default), True
    try:
        return float(raw), False
    except (TypeError, ValueError):
        return float(default), True
