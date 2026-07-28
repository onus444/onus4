"""Per-90 rates — the cold-start-safe estimate of how often a player does it.

Single responsibility: turn the raw counting stats the FPL API gives us
(minutes, shots-adjacent xG/xA, goals, assists, saves) into the per-90 RATES
every soccer prop is priced from — shrunk toward a positional baseline so a
thin sample can never produce a wild projection.

This is the module that makes matchday 1 possible. The E0 probe confirmed
last season's totals are readable today (Haaland: 25.50 xG over 2953
minutes), so epoch 1 opens on real prior-season per-90s, blended toward the
current season as gameweeks accumulate — the same "priors first, evidence
later" shape ``niches/basketball/priors.py`` uses.

Pure functions over plain numbers. No I/O, no opponent adjustment (that's
``stat_env``'s job), no minutes scaling (that's ``minutes``').

The module also answers where a rate CAME FROM (``rate_source`` /
``has_player_sample``), because the baseline is a legitimate shrink target and
an illegitimate substitute. Blending a thin real sample toward the positional
prior is honest; handing a player the prior as his entire estimate is a claim
about his job title wearing his name, and callers have to be able to tell the
two apart (CLAUDE.md RULE 1).
"""

from __future__ import annotations

# Positional per-90 baselines — the shrink target when a player's own sample
# is thin. Deliberately coarse and conservative: they exist to keep a
# 20-minute cameo from implying a 3-shots-per-90 striker, not to be precise.
# GKP/DEF/MID/FWD are FPL's position codes.
_BASELINE = {
    "shots":            {"GKP": 0.02, "DEF": 0.55, "MID": 1.10, "FWD": 2.30},
    "shots_on_target":  {"GKP": 0.01, "DEF": 0.18, "MID": 0.38, "FWD": 0.95},
    "goal":             {"GKP": 0.00, "DEF": 0.05, "MID": 0.13, "FWD": 0.38},
    "assists":          {"GKP": 0.01, "DEF": 0.06, "MID": 0.14, "FWD": 0.15},
    "saves":            {"GKP": 3.00, "DEF": 0.00, "MID": 0.00, "FWD": 0.00},
}
_FALLBACK = {"shots": 1.00, "shots_on_target": 0.35, "goal": 0.12,
             "assists": 0.11, "saves": 0.00}

# Minutes of a player's own sample that earn FULL weight on his own rate.
# Below this the estimate shrinks toward the positional baseline (900 ≈ ten
# full matches — enough for a rate to mean something).
FULL_TRUST_MINUTES = 900.0
# How much weight this season's (short) sample gets against last season's
# (long) one once both exist, per 90 minutes played this season.
_CURRENT_PER_MATCH_WEIGHT = 0.06
_MAX_CURRENT_WEIGHT = 0.80


def per90(total, minutes) -> float | None:
    """A raw per-90 rate. None when there aren't enough minutes to divide by
    honestly (a 5-minute cameo's 'rate' is noise, not information)."""
    t, m = _num(total), _num(minutes)
    if t is None or m is None or m < 45.0:
        return None
    return round(t * 90.0 / m, 4)


def baseline_rate(stat: str, position: str | None) -> float:
    """The positional per-90 baseline for a stat — the shrink target."""
    table = _BASELINE.get(stat) or {}
    return table.get(str(position or "").upper(), _FALLBACK.get(stat, 0.0))


def shrunk_rate(stat: str, position: str | None, total, minutes) -> float:
    """One sample's per-90 rate, shrunk toward the positional baseline by how
    much of it we have. Always returns a usable number (the baseline itself
    when the sample is empty), so a debutant still prices honestly."""
    base = baseline_rate(stat, position)
    raw = per90(total, minutes)
    if raw is None:
        return base
    m = _num(minutes) or 0.0
    w = max(0.0, min(1.0, m / FULL_TRUST_MINUTES))
    return round(w * raw + (1.0 - w) * base, 4)


# Where a rate's information actually came from. This is the difference
# between a number ABOUT A PLAYER and a number about his job title.
CURRENT = "current"        # his own minutes this season
PRIOR = "prior"            # his own minutes last season
BASELINE_ONLY = "baseline"  # nobody's minutes — the positional constant


def rate_source(*, current_total=None, current_minutes=None,
                prior_total=None, prior_minutes=None) -> str:
    """Which sample, if any, this player's rate is built from.

    ``blended_rate`` always returns a usable number, which is what makes it
    safe to call — and also what makes it dangerous to trust blindly. When
    neither sample clears the minimum minutes, what comes back is the
    POSITIONAL BASELINE: every forward in the league gets the same figure.
    This function is how a caller finds that out."""
    if per90(current_total, current_minutes) is not None:
        return CURRENT
    if per90(prior_total, prior_minutes) is not None:
        return PRIOR
    return BASELINE_ONLY


def has_player_sample(*, current_total=None, current_minutes=None,
                      prior_total=None, prior_minutes=None) -> bool:
    """Whether the rate says anything at all about THIS player.

    False means the only thing we know is his position, and per CLAUDE.md
    RULE 1 the honest response is to abstain rather than to publish a
    confident number that is really a statement about a job title.

    Note a real, meaningful ZERO counts as a sample: a striker with 0 goals in
    2000 minutes is a fact about him, not a gap."""
    return rate_source(current_total=current_total,
                       current_minutes=current_minutes,
                       prior_total=prior_total,
                       prior_minutes=prior_minutes) != BASELINE_ONLY


def blended_rate(stat: str, position: str | None, *,
                 current_total=None, current_minutes=None,
                 prior_total=None, prior_minutes=None) -> float:
    """The per-90 rate the model prices from: this season's sample blended
    with last season's, each already shrunk toward the positional baseline.

    Early in a season (the epoch-1 cold start) this is essentially last
    season's rate; by midseason the current campaign dominates. With neither
    sample it degrades to the positional baseline — never to a guess."""
    cur_m = _num(current_minutes) or 0.0
    prior = shrunk_rate(stat, position, prior_total, prior_minutes)
    # No current OBSERVATION of this stat → the prior stands alone. Without
    # this the current-minutes figure would drag a positional baseline into a
    # perfectly good prior: the shot history supplies minutes for shots and
    # shots-on-target, and goals/assists would otherwise be blended toward
    # their baseline on the strength of a sample that says nothing about them.
    if cur_m <= 0 or _num(current_total) is None:
        return prior
    cur = shrunk_rate(stat, position, current_total, current_minutes)
    if _num(prior_minutes) is None or (_num(prior_minutes) or 0) <= 0:
        return cur                      # no prior season (a new arrival)
    w = min(_MAX_CURRENT_WEIGHT,
            (cur_m / 90.0) * _CURRENT_PER_MATCH_WEIGHT)
    return round(w * cur + (1.0 - w) * prior, 4)


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------- structural priors
def structural_profiles(league) -> dict:
    """``{market_type: StructuralProfile}`` for one soccer competition — handed
    to ``bet_priority.score_bet_types(structural=...)`` so the predictability
    ranking speaks this sport's types.

    The honest soccer ordering: SAVES are the most structural prop we offer (a
    keeper plays the full match and his workload is driven by the opponent's
    shot volume — a big, stable sample), then SHOTS, then shots on target.
    ASSISTS are the noisiest counting stat in the sport (they require a
    teammate to finish), and the ANYTIME GOALSCORER is a low-probability tail
    event like MLB's home run — real, but never mistaken for a lock."""
    from bet_priority.scoring import StructuralProfile
    mt = league.market_type
    return {
        mt("saves"): StructuralProfile(
            single_actor=0.85, data_quality=0.80, opportunity_sample=0.85),
        mt("shots"): StructuralProfile(
            single_actor=0.80, data_quality=0.80, opportunity_sample=0.70),
        mt("shots_on_target"): StructuralProfile(
            single_actor=0.80, data_quality=0.80, opportunity_sample=0.55),
        mt("goal"): StructuralProfile(
            single_actor=0.75, data_quality=0.80, opportunity_sample=0.30),
        mt("assists"): StructuralProfile(
            single_actor=0.45, data_quality=0.80, opportunity_sample=0.30),
    }
