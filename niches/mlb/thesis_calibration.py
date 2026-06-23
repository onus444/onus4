"""Learn a per-prop-type probability correction from settled angle outcomes.

Single responsibility: turn the accumulated record of "we predicted the event at
P, here's whether it happened" into a small, bounded shift that makes the next
angle's probability better match reality — platform-agnostic, scored purely on
whether the player did the thing, never on any bet.

The correction is deliberately conservative: it is learned on one half of the
settled sample and applied ONLY if it improves the Brier score on the other half
(a holdout), and it is clamped to a small magnitude. So a real, persistent
miscalibration earns a correction while noise on a thin sample changes nothing.
Holds no SQL (the repo's job) and no model math — pure functions over plain rows.
"""

from __future__ import annotations

# Below this many settled angles for a type, learn nothing (too noisy to trust).
_MIN_SAMPLE = 40
# The most a learned correction may move a probability (clamped both here and in
# apply_shift). A calibration nudge, never a takeover of the model.
_MAX_SHIFT = 0.10
_PROB_FLOOR, _PROB_CEIL = 0.03, 0.97


def _event(row: dict) -> int | None:
    """Whether the prop EVENT happened (the over/at-least), recovered from the
    angle's win/loss and side: a YES lean wins iff the event happened."""
    outcome = row.get("outcome")
    if outcome is None:
        return None
    return int(outcome) if str(row.get("side")).upper() == "YES" \
        else 1 - int(outcome)


def _clamp(p: float) -> float:
    return max(_PROB_FLOOR, min(_PROB_CEIL, p))


def _brier(rows: list[tuple[float, int]], shift: float) -> float:
    return sum((_clamp(p + shift) - e) ** 2 for p, e in rows) / len(rows)


def learn_shifts(settled: list[dict], *, min_sample: int = _MIN_SAMPLE,
                 max_shift: float = _MAX_SHIFT) -> dict[str, float]:
    """``{market_type: probability_shift}`` for the types whose correction
    demonstrably improves a holdout. Types without enough data — or whose
    correction doesn't help out-of-sample — are simply absent (no change)."""
    by_type: dict[str, list[tuple[float, int]]] = {}
    for r in settled:
        mp = r.get("model_prob")
        event = _event(r)
        if mp is None or event is None:
            continue
        by_type.setdefault(r.get("market_type") or "?", []).append(
            (float(mp), event))

    shifts: dict[str, float] = {}
    for mtype, rows in by_type.items():
        if len(rows) < min_sample:
            continue
        mid = len(rows) // 2
        train, test = rows[:mid], rows[mid:]
        if not train or not test:
            continue
        # The mean calibration gap on TRAIN (realized − predicted), clamped.
        gap = (sum(e for _, e in train) / len(train)
               - sum(p for p, _ in train) / len(train))
        shift = max(-max_shift, min(max_shift, gap))
        if abs(shift) < 0.01:
            continue
        # Apply only if it helps on the held-out half.
        if _brier(test, shift) < _brier(test, 0.0):
            shifts[mtype] = round(shift, 4)
    return shifts


def apply_shift(prob: float, market_type: str, shifts: dict[str, float]) -> float:
    """The calibrated probability: the model's number nudged by the learned,
    bounded per-type shift (or unchanged when none is proven)."""
    return _clamp(float(prob) + (shifts or {}).get(market_type, 0.0))
