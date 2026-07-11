"""Pick the day's marketing batch — the picks we're most sure of, spread out.

Single responsibility: from the durable published angles for today plus the
per-type track-record scores, choose the batch worth marketing. Pure and
deterministic — no I/O. Two ideas drive it, exactly per the brief:

  * lean into TYPES the system has proven good at (strikeouts, etc.): the
    dominant weight is ``bet_priority``'s per-type score, which already blends
    structural predictability with realized ROI + calibration. So on a normal
    day the batch is strikeout-heavy because that's where the edge has been.
  * only market what's real and buyable NOW: candidates come straight from the
    published-angle record, so every pick is a game a viewer can go unlock. We
    drop invalidated calls, low-confidence calls, and anything the market fades.

Spread across games (parlay legs, not one game) is enforced with a per-game cap.
"""

from __future__ import annotations

# A pick must clear this confidence to be marketed — we only post ones we're
# reasonably sure of (medium tier and up); the day's data still ranks within.
DEFAULT_MIN_CONFIDENCE = 0.55


def qualifies(angle: dict, *, min_confidence: float = DEFAULT_MIN_CONFIDENCE,
              prime_only: bool = True) -> bool:
    """Is this published angle fit to market? Real, buyable, and one we stand
    behind: active (not invalidated), has a side, clears the confidence floor,
    and isn't a lean the market prices against us (never feature a ``-EV``).

    ``prime_only`` (the default) keeps the shop window to the CREAM: only
    ``grade == 'prime'`` angles — honest, post-shrink +EV on a side whose settled
    record isn't against it — are marketed. With it off, everything but a
    ``pass`` (a proven-negative / -EV side) qualifies."""
    if angle.get("invalidated"):
        return False
    if not angle.get("side") or not angle.get("player"):
        return False
    if float(angle.get("confidence") or 0.0) < min_confidence:
        return False
    if angle.get("market_verdict") == "-EV":
        return False
    grade = angle.get("grade")
    if prime_only:
        return grade == "prime"
    return grade != "pass"


def marketing_score(angle: dict, type_scores: dict) -> float:
    """How marketable a qualifying angle is. Type strength dominates (the
    'we've been better at strikeouts' lean); the angle's own confidence modulates
    it; a ``strong`` call and a ``+EV`` read get a small nudge."""
    entry = (type_scores or {}).get(str(angle.get("market_type") or "")) or {}
    type_score = float(entry.get("score", 0.4))
    conf = float(angle.get("confidence") or 0.0)
    base = type_score * (0.5 + 0.5 * conf)
    if angle.get("strength") == "strong":
        base += 0.10
    if angle.get("market_verdict") == "+EV":
        base += 0.05
    if angle.get("grade") == "prime":
        base += 0.15                       # the cream leads the thread
    return base


def select_marketing_angles(candidates: list, type_scores: dict, *,
                            batch_size: int = 12, per_game_cap: int = 4,
                            per_type_cap: int | None = 4,
                            min_confidence: float = DEFAULT_MIN_CONFIDENCE,
                            prime_only: bool = True) -> list:
    """The marketing batch: the top ``batch_size`` qualifying angles by marketing
    score, spread out by two caps so a batch is varied, not monotonous —
    ``per_game_cap`` per game (parlay legs, not one game) AND ``per_type_cap`` per
    bet type (a mix of strikeouts / total bases / hits, not twelve home runs).
    Highest-score picks still lead; the caps just stop any one game or type from
    crowding the batch. Ties break by angle_id for stability. ``per_type_cap`` of
    None disables the type cap."""
    qualified = [c for c in (candidates or [])
                 if qualifies(c, min_confidence=min_confidence,
                              prime_only=prime_only)]
    ranked = sorted(
        qualified,
        key=lambda c: (marketing_score(c, type_scores), -int(c.get("angle_id") or 0)),
        reverse=True)
    picked: list = []
    per_game: dict = {}
    per_type: dict = {}
    for c in ranked:
        pk = c.get("game_pk")
        mt = str(c.get("market_type") or "")
        if per_game.get(pk, 0) >= per_game_cap:
            continue
        if per_type_cap is not None and per_type.get(mt, 0) >= per_type_cap:
            continue
        picked.append(c)
        per_game[pk] = per_game.get(pk, 0) + 1
        per_type[mt] = per_type.get(mt, 0) + 1
        if len(picked) >= batch_size:
            break
    return picked
