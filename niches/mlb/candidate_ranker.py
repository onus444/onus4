"""Soft-spot candidate ranking for MLB player props.

Single responsibility: given the day's already-priced prop views (model
probability, confidence, and edge vs the market — produced by the quant models
and assembled by ``live_board``), score how strong a betting opportunity each
one is and return a focused, ranked shortlist. This is the "find the soft spots"
step: the weak hitter the model rates very unlikely to reach his line against a
high-strikeout starter surfaces as a high-conviction, high-edge candidate; the
coin-flip props fall to the bottom and are dropped.

It does NO pricing, NO data fetching, and NO AI — it consumes numbers the models
already computed, so it is pure, deterministic, and cheap. The quant models own
the baseball reasoning (season rates, opposing arsenal, park); this module only
ranks their conclusions so the system spends its attention (and the AI veto, and
the operator's Discord) on the few props that actually look like edges.
"""

from __future__ import annotations

from typing import Optional

# How the soft-spot score is built. A strong candidate is one where the model is
# (a) confident in its read, (b) decisive (far from a 50/50 coin flip — a genuine
# mismatch), and (c) paid for it by the market (a real edge on the chosen side).
_W_EDGE = 0.50
_W_CONVICTION = 0.30
_W_CONFIDENCE = 0.20

# An edge (model minus market, on the chosen side) at/above this is "full marks"
# for the edge component. 12c on a binary contract is already a large mispricing.
_EDGE_REF = 0.12

# Defaults for selecting the shortlist that gets the AI veto + Discord.
DEFAULT_MIN_SCORE = 0.45
DEFAULT_MAX_PER_GAME = 3
DEFAULT_MAX_TOTAL = 12


def score_candidate(prop: dict) -> float:
    """A soft-spot score in [0,1] for one priced prop view.

    Reads ``confidence``, ``model_prob``, and ``net_edge`` (the edge already on
    the chosen side) from the view. A prop with no direction, no model
    probability, or a non-positive edge scores 0 — it is not an opportunity. The
    score is intentionally monotonic in each input so ranking is stable and
    explainable."""
    if not prop.get("direction"):
        return 0.0
    model_prob = _num(prop.get("model_prob"))
    if model_prob is None:
        return 0.0
    edge = _num(prop.get("net_edge"))
    if edge is None or edge <= 0.0:
        # No paid edge on the chosen side → not a soft spot to bet, however
        # lopsided the model is. (A huge edge with no price is handled upstream.)
        return 0.0

    edge_factor = min(1.0, edge / _EDGE_REF)
    conviction = min(1.0, abs(model_prob - 0.5) / 0.5)
    confidence = _clamp01(_num(prop.get("confidence")) or 0.0)
    score = (_W_EDGE * edge_factor
             + _W_CONVICTION * conviction
             + _W_CONFIDENCE * confidence)
    return round(_clamp01(score), 4)


def rank_candidates(props: list[dict]) -> list[dict]:
    """Return ``props`` sorted strongest-first, each stamped with its
    ``soft_spot_score``. Non-opportunities (score 0) keep their place at the
    bottom. Pure — returns the same dict objects, mutated with the score, in a
    new ordered list."""
    for p in props or []:
        p["soft_spot_score"] = score_candidate(p)
    return sorted(props or [], key=lambda p: p.get("soft_spot_score", 0.0),
                  reverse=True)


def select_candidates(props: list[dict], *,
                      min_score: float = DEFAULT_MIN_SCORE,
                      max_per_game: int = DEFAULT_MAX_PER_GAME,
                      max_total: int = DEFAULT_MAX_TOTAL) -> list[dict]:
    """The focused shortlist: the strongest soft spots, capped per game and
    overall so one game can't crowd out the slate and the operator gets a short,
    high-signal list. Only ``actionable`` props clearing ``min_score`` qualify.
    Returns them ranked strongest-first."""
    ranked = rank_candidates(props)
    per_game: dict = {}
    out: list[dict] = []
    for p in ranked:
        if len(out) >= max_total:
            break
        if not p.get("actionable"):
            continue
        if p.get("soft_spot_score", 0.0) < min_score:
            continue
        pk = p.get("matched_game_pk")
        if per_game.get(pk, 0) >= max_per_game:
            continue
        per_game[pk] = per_game.get(pk, 0) + 1
        out.append(p)
    return out


def _num(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))
