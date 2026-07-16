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

from props_core.outcomes import event_occurred

# Below this many settled angles for a type, learn nothing (too noisy to trust).
_MIN_SAMPLE = 40
# The most a learned correction may move a probability. A calibration nudge, never
# a takeover of the model — and every shift is holdout-validated before it applies.
_MAX_SHIFT = 0.10
# With a LARGE settled sample the persistent-bias hypothesis has real evidence, so
# the cap widens: a +8% gap that survives 150+ settlements and the holdout gate is
# a fact about the model, not noise — clamping it to 0.10 would leave known
# overconfidence in every published number. The holdout Brier gate stays the
# safety: a wider shift still only applies when it demonstrably improves
# out-of-sample calibration.
_LARGE_SAMPLE = 150
_MAX_SHIFT_LARGE = 0.18
# Structurally-biased types whose PROVEN, holdout-validated calibration gap exceeds
# even the large-sample cap earn a wider one. Total bases forced this: a Poisson
# tail under-models a stat one swing can move by 4, so it ran ~+18% over-confident
# over 150+ settled angles.
_MAX_SHIFT_BY_TYPE = {"player_total_bases": 0.22}
_PROB_FLOOR, _PROB_CEIL = 0.03, 0.97


def _max_shift_for(market_type: str, default: float = _MAX_SHIFT,
                   sample: int = 0) -> float:
    """The shift cap a type has earned: the explicit per-type override wins;
    otherwise a big settled sample widens the default (bias proven at scale)."""
    if market_type in _MAX_SHIFT_BY_TYPE:
        return _MAX_SHIFT_BY_TYPE[market_type]
    if int(sample) >= _LARGE_SAMPLE:
        return max(default, _MAX_SHIFT_LARGE)
    return default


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
        event = event_occurred(r)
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
        # The mean calibration gap on TRAIN (realized − predicted), clamped to the
        # cap the type has EARNED: explicit override > large-sample widening >
        # the conservative default.
        cap = _max_shift_for(mtype, max_shift, sample=len(rows))
        gap = (sum(e for _, e in train) / len(train)
               - sum(p for p, _ in train) / len(train))
        shift = max(-cap, min(cap, gap))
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


# ------------------------------------------------------------ sided variant
# A per-type shift averages away side asymmetry — the exact signal the WNBA
# receipts showed (threes NO 62% while threes YES ran 31%). The sided variant
# learns a separate correction for each half of the probability spectrum:
# ``hi`` (model says the event is MORE likely than not — the rows that become
# YES calls) and ``lo`` (the under half). Same holdout gate, same clamps,
# smaller per-bucket sample floor because each cell is half the data.
_SIDED_MIN_SAMPLE = 25


def _bucket(model_prob: float) -> str:
    return "hi" if float(model_prob) >= 0.5 else "lo"


def learn_sided_shifts(settled: list[dict], *,
                       min_sample: int = _SIDED_MIN_SAMPLE,
                       max_shift: float = _MAX_SHIFT) -> dict[tuple, float]:
    """``{(market_type, 'hi'|'lo'): probability_shift}`` — the per-side
    calibration corrections that survive their holdout. Buckets without enough
    data, or whose correction doesn't help out-of-sample, are absent."""
    by_cell: dict[tuple, list[tuple[float, int]]] = {}
    for r in settled:
        mp = r.get("model_prob")
        event = event_occurred(r)
        if mp is None or event is None:
            continue
        cell = (r.get("market_type") or "?", _bucket(float(mp)))
        by_cell.setdefault(cell, []).append((float(mp), event))

    shifts: dict[tuple, float] = {}
    for cell, rows in by_cell.items():
        if len(rows) < min_sample:
            continue
        mid = len(rows) // 2
        train, test = rows[:mid], rows[mid:]
        if not train or not test:
            continue
        cap = _max_shift_for(cell[0], max_shift, sample=len(rows))
        gap = (sum(e for _, e in train) / len(train)
               - sum(p for p, _ in train) / len(train))
        shift = max(-cap, min(cap, gap))
        if abs(shift) < 0.01:
            continue
        if _brier(test, shift) < _brier(test, 0.0):
            shifts[cell] = round(shift, 4)
    return shifts


def apply_sided_shift(prob: float, market_type: str,
                      shifts: dict[tuple, float]) -> float:
    """The calibrated probability under the sided corrections: the bucket is
    read off the probability itself (>= 0.5 → 'hi'), so the caller needs no
    side at apply time."""
    p = float(prob)
    return _clamp(p + (shifts or {}).get((market_type, _bucket(p)), 0.0))
