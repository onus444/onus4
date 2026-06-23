"""Learn each prop type's TRUE typical rate from settled outcomes.

Single responsibility: replace the hand-set v1 baseline (the "typical" YES/over
probability an angle's edge is measured against) with the rate the event actually
happens at, observed across settled angles. Because every projected starter gets
an angle — not just the standouts — the settled set is a broad, representative
sample of the league, so its realized event rate is a fair estimate of "typical".

Conservative by construction: the realized rate is shrunk toward the v1 default
by sample size, so a thin history barely moves the baseline and a deep one grounds
it in reality. This corrects a baseline that's set too high or too low (which
would bias the whole slate toward fades or backs) — the edge reference becomes a
source of truth instead of a guess. Pure functions over plain rows; never raises.
"""

from __future__ import annotations

from niches.mlb.thesis_outcomes import event_occurred

# Below this many settled angles for a type, keep the v1 default (too thin to
# trust). K sets how fast the realized rate takes over as the sample grows.
_MIN_SAMPLE = 30
_SHRINK_K = 40.0


def learn_baselines(settled: list[dict], defaults: dict[str, float], *,
                    min_sample: int = _MIN_SAMPLE,
                    k: float = _SHRINK_K) -> dict[str, float]:
    """``{market_type: baseline}`` for the types with enough settled history, each
    the realized event rate shrunk toward its v1 default by sample size. Types
    without enough data are absent, so the caller falls back to the default."""
    by_type: dict[str, list[int]] = {}
    for r in settled:
        event = event_occurred(r)
        if event is None:
            continue
        by_type.setdefault(r.get("market_type") or "?", []).append(event)

    out: dict[str, float] = {}
    for mtype, events in by_type.items():
        default = defaults.get(mtype)
        n = len(events)
        if default is None or n < min_sample:
            continue
        realized = sum(events) / n
        w = n / (n + k)
        out[mtype] = round((1.0 - w) * float(default) + w * realized, 4)
    return out
