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


def poisson_at_least(lam: float, n: int) -> float:
    """P(X >= n) for X ~ Poisson(lam). Kalshi quotes its daily player props as
    ``Player: N+`` — an integer 'at least N', NOT 'over a line'. P(X >= N) is
    P(X > N-1), so this is ``poisson_over(lam, N-1)``. n<=0 is the certain event."""
    if n <= 0:
        return 1.0
    return poisson_over(lam, int(n) - 1)


def tail_family(lam: float, thresholds, mode: str = "at_least") -> dict:
    """``{threshold: P(threshold)}`` for a family of nested lines read off the
    SAME Poisson(lam), guaranteed monotonically non-increasing as the line rises
    (P(>=6) <= P(>=5)). One distribution, computed once — so nested markets on a
    player/game (5+, 6+ total bases) can never disagree. Callers that price each
    threshold as a separate market should read from this instead of clamping each
    tail independently (which can collapse distinct small tails to one value)."""
    out: dict = {}
    prev = 1.0
    for t in sorted(thresholds, key=float):
        p = min(prev, prob_for_threshold(lam, float(t), mode))
        out[t] = p
        prev = p
    return out


def prob_for_threshold(lam: float, threshold: float,
                       mode: str = "over") -> float:
    """YES probability for a count prop, honoring how the market is quoted.

    ``mode='over'``     -> P(X > floor(threshold)); a half-line like 2.5 settles
                           YES on 3+ (the sportsbook over/under convention).
    ``mode='at_least'`` -> P(X >= round(threshold)); the Kalshi ``N+`` convention.

    One seam so every count model (strikeouts, hits, total bases, H+R+RBI) shares
    the same, tested threshold semantics instead of each re-deriving the tail."""
    if str(mode) == "at_least":
        return poisson_at_least(lam, int(round(float(threshold))))
    return poisson_over(lam, float(threshold))
