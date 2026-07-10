"""Structural predictability scoring for bet TYPES.

Single responsibility: score how intrinsically learnable each bet type is —
structural priors first (single-actor dependency, data quality, per-game
opportunity sample), realized per-type ROI/calibration feedback blended in once
a type has a track record. Pure and deterministic: no I/O, no model math; it
consumes aggregates other modules computed and produces a ranking + tier.

This is NOT the candidate ranker (which scores individual priced props for a
slate); see README.md for the distinction and for why strikeouts define the
scoring axes.
"""

from __future__ import annotations

from dataclasses import dataclass

# Axis weights: single-actor dependency dominates (the strikeout lesson — fewer
# external actors is what makes a type learnable), per-game trials next (a high
# Poisson mean has a well-behaved tail), source coverage last.
_W_SINGLE_ACTOR = 0.45
_W_OPPORTUNITY = 0.30
_W_DATA_QUALITY = 0.25

# Shrinkage for the realized-feedback blend: with K=30, ~30 settled bets pull
# the score halfway to the empirical read. Mirrors the matchup-history
# philosophy — never let a tiny sample override the structural prior.
_FEEDBACK_SHRINK_K = 30.0

# Tier cutpoints on the final 0-1 score.
_TIER_HIGH = 0.65
_TIER_MEDIUM = 0.45

TIER_HIGH = "high"
TIER_MEDIUM = "medium"
TIER_LOW = "low"


@dataclass(frozen=True)
class StructuralProfile:
    """The three structural axes for one bet type, each scored 0-1."""
    single_actor: float       # fewer external actors = higher
    data_quality: float       # driving stat well-covered + stable in our sources
    opportunity_sample: float  # per-game trials behind the modeled rate

    @property
    def score(self) -> float:
        return round(_W_SINGLE_ACTOR * self.single_actor
                     + _W_OPPORTUNITY * self.opportunity_sample
                     + _W_DATA_QUALITY * self.data_quality, 4)


# The structural priors, grounded in README.md's "why strikeouts win" analysis.
# Axis calls, briefly:
#   * strikeouts — the template: the pitcher's own skill vs an aggregate lineup
#     rate, dense K/9 + team-K% coverage, ~20-27 batters faced per start.
#   * stolen bases — single-player skill (speed vs catcher arm), stable and
#     measurable, but only 1-2 genuine chances per game.
#   * walks — batter's own plate discipline vs pitcher command; BB% is dense and
#     stable; ~4 PA per game.
#   * hits — own contact skill but heavy BABIP noise on ~4 PA.
#   * home runs — own power (Statcast-measurable) but a rare event on ~4 PA.
#   * total bases — the calibration ledger's overconfident loss leak: needs the
#     game to unfold (extra-base sequencing, pitching changes).
#   * hits+runs+RBIs — runs and RBIs depend on teammates reaching base or
#     driving the subject in: the most external-actor-dependent type modeled.
DEFAULT_STRUCTURAL: dict[str, StructuralProfile] = {
    "player_strikeouts": StructuralProfile(
        single_actor=0.90, data_quality=0.90, opportunity_sample=0.90),
    # outs recorded — the densest per-game sample we model (~15-21 outs/start), so
    # opportunity_sample tops the board; workload/IP is well covered. single_actor
    # a notch below strikeouts: outs add the manager's hook as a second actor (K's
    # are the pitcher's skill vs an aggregate lineup rate alone).
    "player_pitcher_outs": StructuralProfile(
        single_actor=0.80, data_quality=0.85, opportunity_sample=0.95),
    "player_stolen_bases": StructuralProfile(
        single_actor=0.85, data_quality=0.75, opportunity_sample=0.35),
    "player_walks": StructuralProfile(
        single_actor=0.75, data_quality=0.85, opportunity_sample=0.50),
    "player_hits": StructuralProfile(
        single_actor=0.60, data_quality=0.80, opportunity_sample=0.50),
    "player_home_run": StructuralProfile(
        single_actor=0.70, data_quality=0.80, opportunity_sample=0.35),
    "player_total_bases": StructuralProfile(
        single_actor=0.40, data_quality=0.70, opportunity_sample=0.50),
    "player_hits_runs_rbis": StructuralProfile(
        single_actor=0.25, data_quality=0.70, opportunity_sample=0.50),
}


def score_bet_types(roi_rows: list | None = None,
                    calibration_rows: list | None = None,
                    structural: dict | None = None) -> dict[str, dict]:
    """``{market_type: {score, tier, structural, empirical, bets}}`` for every
    known type, strongest first when iterated sorted by score.

    ``roi_rows`` / ``calibration_rows`` are the thesis repo's ``type_roi()`` /
    ``type_calibration()`` outputs (or None early on). The empirical read blends
    into the structural prior with weight ``bets / (bets + K)`` so an unproven
    type keeps its prior and a well-settled one converges on reality."""
    structural = structural if structural is not None else DEFAULT_STRUCTURAL
    roi_by_type = _aggregate_roi(roi_rows or [])
    gap_by_type = {str(r.get("market_type")): r for r in calibration_rows or []
                   if r.get("market_type")}
    out: dict[str, dict] = {}
    for mtype, profile in structural.items():
        base = profile.score
        empirical, bets = _empirical_score(roi_by_type.get(mtype),
                                           gap_by_type.get(mtype))
        if empirical is None:
            score = base
        else:
            weight = bets / (bets + _FEEDBACK_SHRINK_K)
            score = (1.0 - weight) * base + weight * empirical
        score = round(max(0.0, min(1.0, score)), 4)
        out[mtype] = {
            "market_type": mtype,
            "score": score,
            "tier": _tier(score),
            "structural": base,
            "empirical": empirical,
            "bets": bets,
        }
    return out


def predictability_tier(market_type: str | None,
                        scores: dict | None = None) -> str | None:
    """The tier for one type from a ``score_bet_types`` result (or the pure
    structural default when none is given). None for unknown types — an unscored
    type makes no claim rather than a false one."""
    if not market_type:
        return None
    scores = scores if scores is not None else score_bet_types()
    entry = scores.get(str(market_type))
    return entry["tier"] if entry else None


def stamp_predictability(cards: list[dict], scores: dict | None = None) -> None:
    """Annotate angle cards in place with their type's ``predictability_tier`` /
    ``predictability_score`` so every published surface (board, feed) can
    downweight low-predictability types. Unknown types are left unstamped."""
    scores = scores if scores is not None else score_bet_types()
    for card in cards or []:
        entry = scores.get(str(card.get("market_type") or ""))
        if entry:
            card["predictability_tier"] = entry["tier"]
            card["predictability_score"] = entry["score"]


def rank_bet_types(scores: dict | None = None) -> list[dict]:
    """The scored types as a list, most predictable first — the 'what should the
    engine (and the product) lead with' ordering."""
    scores = scores if scores is not None else score_bet_types()
    return sorted(scores.values(), key=lambda e: e["score"], reverse=True)


# ------------------------------------------------------------------ internals
def _aggregate_roi(roi_rows: list) -> dict[str, dict]:
    """Fold per-(type, side) ROI rows into one bet-weighted read per type."""
    agg: dict[str, dict] = {}
    for r in roi_rows:
        mtype = str(r.get("market_type") or "")
        bets = int(r.get("bets") or 0)
        roi = r.get("roi")
        if not mtype or bets <= 0 or roi is None:
            continue
        a = agg.setdefault(mtype, {"bets": 0, "roi_sum": 0.0})
        a["bets"] += bets
        a["roi_sum"] += float(roi) * bets
    return {m: {"bets": a["bets"], "roi": a["roi_sum"] / a["bets"]}
            for m, a in agg.items() if a["bets"]}


def _empirical_score(roi: dict | None, cal: dict | None):
    """``(score_0_1, bets)`` from a type's realized ROI and calibration gap, or
    ``(None, 0)`` when there's no settled evidence yet. ROI (the money truth)
    carries 60%: break-even maps to 0.5, ±0.5/unit maps to 0/1. Calibration
    honesty carries 40%: a zero gap maps to 1, a 0.15 absolute gap to 0."""
    if not roi and not cal:
        return None, 0
    parts: list[tuple[float, float]] = []   # (weight, component)
    bets = 0
    if roi:
        bets = int(roi.get("bets") or 0)
        roi_score = max(0.0, min(1.0, 0.5 + float(roi["roi"])))
        parts.append((0.6, roi_score))
    if cal:
        gap = abs(float(cal.get("gap") or 0.0))
        cal_score = max(0.0, 1.0 - gap / 0.15)
        parts.append((0.4, cal_score))
        bets = max(bets, int(cal.get("games") or 0))
    total_w = sum(w for w, _ in parts)
    return sum(w * c for w, c in parts) / total_w, bets


def _tier(score: float) -> str:
    if score >= _TIER_HIGH:
        return TIER_HIGH
    if score >= _TIER_MEDIUM:
        return TIER_MEDIUM
    return TIER_LOW
