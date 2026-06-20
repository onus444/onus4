"""Poisson tail probabilities for count-based player props.

Single responsibility: turn an expected count (lambda) and a Kalshi line into the
over / at-least probabilities the prop models price. Pure math — no data access,
no model logic — so every count prop (strikeouts, hits, total bases, ...) shares
one tested implementation instead of copying the recurrence.
"""

from __future__ import annotations

import math


def poisson_over(lam: float, line: float) -> float:
    """P(X > line) for X ~ Poisson(lam). A Kalshi ``2.5 strikeouts`` line settles
    YES on 3+, so ``X > line`` (with a non-integer line) is exactly the over.
    Sums the PMF up to floor(line) via the stable multiplicative recurrence."""
    lam = max(0.0, float(lam))
    k = math.floor(float(line))
    term = math.exp(-lam)
    cdf = term
    for i in range(1, k + 1):
        term *= lam / i
        cdf += term
    return max(0.0, min(1.0, 1.0 - cdf))


def poisson_at_least_one(lam: float) -> float:
    """P(X >= 1) for X ~ Poisson(lam) — the yes/no event probability (e.g. a
    batter records at least one home run)."""
    return 1.0 - math.exp(-max(0.0, float(lam)))
