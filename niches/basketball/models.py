"""Basketball prop pricing — one honest probability per stat line.

Single responsibility: turn a player's projected production into P(over the
line), with the distribution matched to how each stat actually behaves (the
outs-model lesson: never force-fit Poisson):

  * threes / assists / rebounds — small-count stats that accrue play by play:
    a Poisson tail on ``rate × minutes × environment`` (``props_core.poisson``,
    the exact strikeouts template). Real overdispersion in rebounds/assists is
    the calibration layer's job to correct, as it did for MLB.
  * points / PRA — sums of 2s/3s/FTs (and components): NOT Poisson. A normal
    tail centered on the projection with the player's OWN game-log standard
    deviation — a star's 18±7 and a role player's 8±3 are different bets at
    the same line.

Everything here is pure math over numbers the substrate already computed
(rate, minutes, factors, sd). No I/O, no ESPN shapes.
"""

from __future__ import annotations

import math

from props_core.poisson import prob_for_threshold

# Probability floor/ceiling — matches the MLB models' honesty clamp.
_P_LO, _P_HI = 0.03, 0.97
# A normal tail needs a real spread: below this the player's log is telling us
# 'no variance data', so a conservative fraction of the mean stands in.
_MIN_SD_FRAC = 0.22
# Stats priced with the Poisson tail (counts); everything else prices normal.
_COUNT_STATS = frozenset({"threes", "assists", "rebounds"})


def expected_value(rate_per_min, minutes, opp_factor=1.0,
                   usage_factor=1.0) -> float | None:
    """The projected stat: per-minute rate × projected minutes × the bounded
    matchup environment × the usage lift. None when either driver is missing —
    the model abstains rather than guesses."""
    if rate_per_min is None or minutes is None:
        return None
    return (float(rate_per_min) * float(minutes)
            * float(opp_factor or 1.0) * float(usage_factor or 1.0))


def prob_over(stat: str, mean: float | None, line, *,
              sd: float | None = None,
              threshold_mode: str = "over") -> float | None:
    """P(player's ``stat`` goes over ``line``) under the stat's honest
    distribution. None when the projection is missing (abstain)."""
    if mean is None or line is None:
        return None
    mean = max(0.05, float(mean))
    if stat in _COUNT_STATS:
        p = prob_for_threshold(mean, float(line), threshold_mode)
    else:
        p = _normal_over(mean, _effective_sd(mean, sd), float(line),
                         threshold_mode)
    return max(_P_LO, min(_P_HI, p))


def _effective_sd(mean: float, sd) -> float:
    """The tail width: the player's own game-log sd when real, else the
    conservative fraction-of-mean floor (never a zero-width certainty)."""
    floor = _MIN_SD_FRAC * mean
    try:
        return max(floor, float(sd)) if sd is not None else floor
    except (TypeError, ValueError):
        return floor


def _normal_over(mean: float, sd: float, line: float, mode: str) -> float:
    """P(X > line) for X ~ Normal(mean, sd); an ``at_least`` N quote is
    P(X > N - 0.5) (the half-point continuity read)."""
    point = line - 0.5 if str(mode) == "at_least" else line
    if sd <= 0:
        return 1.0 if mean > point else 0.0
    return 0.5 * math.erfc((point - mean) / (sd * math.sqrt(2.0)))
