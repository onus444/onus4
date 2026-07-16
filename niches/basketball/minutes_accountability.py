"""Minutes accountability — grade the projection UPSTREAM of every stat.

Single responsibility: track projected vs ACTUAL minutes for every settled
angle and turn the persistent error into (a) an honest report (MAE + bias — is
the model systematically projecting players onto the floor longer than they
stay?) and (b) a small, bounded, learned correction the next projection
applies. Minutes drive every count stat, but v1 only ever graded the stat
outcome — a 3-minute systematic minutes bias could hide inside every miss
without ever being named. This closes that loop the same way the calibration
shift closes the probability loop: learn on real settled pairs, clamp hard,
apply only at sample.

Pure math over (projected, actual) pairs; the niche persists the rolling track
in system_state and stamps the correction into the build context.
"""

from __future__ import annotations

# Rolling window: enough for a stable read, small enough to track a rotation
# change within a few weeks.
MAX_PAIRS = 400
# The learned correction is a nudge: at most this many minutes, and only once
# a real sample exists.
_MIN_SAMPLE = 30
_MAX_CORRECTION = 2.5

# The system_state key the rolling track lives under (per sport via format).
TRACK_KEY = "{sport}_minutes_track"


def record_pair(track: list | None, projected, actual,
                cap: int = MAX_PAIRS) -> list:
    """The rolling track with one settled (projected, actual) pair appended —
    newest last, capped. Pairs with a missing side are skipped (an unplayed
    DNP settles the ANGLE, not the minutes model)."""
    track = list(track or [])
    try:
        p, a = float(projected), float(actual)
    except (TypeError, ValueError):
        return track
    if a <= 0.0:
        return track
    track.append({"proj": round(p, 2), "actual": round(a, 2)})
    return track[-int(cap):]


def minutes_report(track: list | None) -> dict:
    """``{n, mae, bias, correction}`` over the rolling track. ``bias`` is
    projected − actual (positive = we project players onto the floor LONGER
    than they stay); ``correction`` is the bounded additive fix the next
    projection earns — zero until the sample is real."""
    pairs = [(float(t["proj"]), float(t["actual"]))
             for t in (track or [])
             if isinstance(t, dict) and t.get("proj") is not None
             and t.get("actual") is not None]
    n = len(pairs)
    if n == 0:
        return {"n": 0, "mae": None, "bias": None, "correction": 0.0}
    errs = [p - a for p, a in pairs]
    bias = sum(errs) / n
    mae = sum(abs(e) for e in errs) / n
    correction = 0.0
    if n >= _MIN_SAMPLE:
        correction = max(-_MAX_CORRECTION, min(_MAX_CORRECTION, -bias))
    return {"n": n, "mae": round(mae, 2), "bias": round(bias, 2),
            "correction": round(correction, 2)}
