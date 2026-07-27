"""Soccer prop models — per-90 rate × expected minutes × environment → P(hit).

Single responsibility: the probability math for each modeled prop. Every one
of them is the same honest shape:

    λ  =  per-90 rate  ×  (expected minutes / 90)  ×  opponent env  ×  script
    P  =  Poisson tail at the line   (or P(≥1) for the anytime goalscorer)

with two soccer-specific wrinkles that earn their own functions:

* **Goalkeeper saves** are not a scoring rate — a keeper's saves depend on
  how many shots on target the OPPONENT generates and what share he stops.
  That's modeled directly (opponent SOT-for × his save rate), which is the
  intuition "how often a keeper blocks relative to how often a team shoots on
  target", made explicit.
* **The anytime goalscorer** prop is a yes/no at-least-one call, so it reads
  the Poisson zero-tail rather than an over/under line — and a penalty taker
  gets an explicit λ bump, because spot kicks are a large, identifiable slice
  of a striker's scoring chances.

Pure math over plain numbers — no I/O, no data fetching, no sport plumbing.
Every model returns None when its inputs can't support an honest number, so
the thesis abstains instead of publishing a guess.
"""

from __future__ import annotations

from props_core.poisson import poisson_at_least_one, prob_for_threshold

# λ can never be zero (Poisson needs a positive mean) nor absurd.
_MIN_LAMBDA = 0.01
_MAX_LAMBDA = 12.0
# Probabilities are clamped like every other sport's — no 0% / 100% calls.
_FLOOR, _CEIL = 0.03, 0.97


def expected_count(rate_per90: float | None, minutes_share: float | None,
                   *factors) -> float | None:
    """The Poisson mean for a counting prop: a per-90 rate scaled to the
    minutes we expect, then multiplied by each environment factor (opponent,
    game script, role…). None when the rate or the minutes are unknown, and
    None when the player isn't expected to feature at all — a prop on a
    player who won't play is not a prop."""
    r, share = _num(rate_per90), _num(minutes_share)
    if r is None or share is None or share <= 0 or r <= 0:
        return None
    lam = r * share
    for f in factors:
        fv = _num(f)
        if fv is not None and fv > 0:
            lam *= fv
    return round(max(_MIN_LAMBDA, min(_MAX_LAMBDA, lam)), 4)


def prob_over(lam: float | None, line: float | None,
              threshold_mode: str = "over") -> float | None:
    """P(the call hits) for a counting prop at a line, clamped. Handles both
    O/U half-lines and 'at least N' integer thresholds via the shared tail."""
    if lam is None or line is None:
        return None
    try:
        p = prob_for_threshold(float(lam), float(line), threshold_mode)
    except Exception:  # noqa: BLE001 — a bad line never crashes a build
        return None
    return None if p is None else _clamp(p)


def prob_anytime_goal(lam: float | None) -> float | None:
    """P(scores at least once) — the anytime-goalscorer market. Reads the
    Poisson zero-tail rather than a line."""
    if lam is None:
        return None
    return _clamp(poisson_at_least_one(float(lam)))


def penalty_boost(lam: float | None, is_penalty_taker: bool,
                  team_pen_rate_per90: float | None = None) -> float | None:
    """A goal-scoring λ with the designated penalty taker's spot-kick share
    added. Penalties are a large, identifiable slice of scoring chances that a
    blended per-90 rate under-attributes to whoever currently takes them (the
    role changes mid-season more often than the rate updates)."""
    if lam is None or not is_penalty_taker:
        return lam
    extra = _num(team_pen_rate_per90)
    if extra is None:
        extra = 0.06                      # ~1 penalty per 15 matches, scored
    return round(min(_MAX_LAMBDA, float(lam) + max(0.0, extra)), 4)


def expected_saves(*, opp_sot_per90: float | None,
                   save_rate: float | None,
                   minutes_share: float | None,
                   defensive_env: float | None = None) -> float | None:
    """The keeper-saves mean: how many shots on target the OPPONENT is
    expected to put on him, times the share he stops.

    ``opp_sot_per90``  the opponent's shots-on-target generated per 90.
    ``save_rate``      this keeper's own stopped share (0-1).
    ``defensive_env``  his side's defensive quality as a multiplier on the
                       volume he faces (<1 = a stingy defence limits it).

    None — abstain — when a keeper isn't playing (share 0), when we don't know
    the opponent's volume, or when we haven't measured this keeper's own
    stopped share. Every input here must be REAL; there is nothing to
    substitute that wouldn't be an invention about a named person."""
    sot, rate, share = (_num(opp_sot_per90), _num(save_rate),
                        _num(minutes_share))
    if sot is None or share is None or share <= 0 or sot <= 0:
        return None
    # No substituting a league-typical stopped share for a keeper we haven't
    # measured: that would be a specific claim about a named person built from
    # nothing (CLAUDE.md RULE 1). The caller abstains instead.
    if rate is None or not 0.0 < rate <= 1.0:
        return None
    lam = sot * share * rate
    env = _num(defensive_env)
    if env is not None and env > 0:
        lam *= env
    return round(max(_MIN_LAMBDA, min(_MAX_LAMBDA, lam)), 4)


def save_rate(saves, shots_faced) -> float | None:
    """A keeper's stopped share from his own record. None on a thin sample —
    the model then uses the league-typical rate rather than a fluke."""
    s, f = _num(saves), _num(shots_faced)
    if s is None or f is None or f < 10:
        return None
    return round(max(0.0, min(1.0, s / f)), 4)


def _clamp(p: float) -> float:
    return round(max(_FLOOR, min(_CEIL, float(p))), 4)


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
