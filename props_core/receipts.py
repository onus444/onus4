"""Angle receipts — how ACCURATE a settled call was, not just right/wrong.

Sport-agnostic core: the stat noun a receipt speaks in comes from the
sport's ``stat_label_fn(market_type)`` (each niche binds its own map).

Single responsibility: turn one settled angle (what we projected, the line we
called, what actually happened) into a plain, honest ``receipt``: projected vs
actual, the signed projection error, how far the actual cleared or missed the
called line, and a one-sentence note a customer can read. The trust frame is
accuracy, not bragging: "projected 5.3 total bases, called the safe 2+ line, he
got 3 — cleared" tells a reader the system finds safe edges even when the point
estimate ran high, and an honest miss reads just as plainly.

Pure functions over a settled ledger row — no I/O, no SQL (the repo's job), no
win/loss re-derivation (settlement already stamped ``outcome``). The feed layer
persists what this shapes.
"""

from __future__ import annotations

from props_core.lines import prop_line_clear, prop_line_label
from props_core.outcomes import event_occurred

def build_receipt(row: dict, stat_label_fn=None) -> dict | None:
    """The receipt for one SETTLED ledger row, or None when the row isn't
    settled (no ``outcome``) or carries no ``actual_value`` to grade against.

    Reads: market_type, side, line, threshold_mode, outcome, actual_value,
    expected_value (the projection — may be absent on old rows), player,
    game_pk, date_ct, confidence, model_prob. Every optional field degrades to
    an absent/None receipt field, never a crash."""
    if row.get("outcome") is None:
        return None
    actual = _num(row.get("actual_value"))
    if actual is None:
        return None
    market_type = row.get("market_type")
    side = str(row.get("side") or "").upper()
    line = _num(row.get("line"))
    mode = row.get("threshold_mode") or "over"
    projected = _num(row.get("expected_value"))
    stat = ((stat_label_fn(market_type) if stat_label_fn else "")
            or row.get("expected_stat") or "")
    line_label = prop_line_label(line, mode, stat) if line is not None else None

    call_hit = bool(int(row.get("outcome")))          # did OUR lean win
    event = event_occurred(row)                       # did the over/at-least hit
    cleared_by = _cleared_by(actual, line, mode)
    error = round(projected - actual, 2) if projected is not None else None

    return {
        "game_pk": row.get("game_pk"),
        "date_ct": row.get("date_ct"),
        "player": row.get("player"),
        "market_type": market_type,
        "side": side,
        "line": line,
        "line_label": line_label,
        "projected": projected,
        "projected_stat": stat or None,
        "actual": actual,
        "call_hit": call_hit,
        "event_hit": bool(event) if event is not None else None,
        # Signed accuracy: + = the projection ran high, - = ran low. The number
        # the memory layer learns per-type bias from.
        "projection_error": error,
        # How far the actual landed above (+) or below (-) the called line —
        # the "safe line still cleared" story in one number.
        "cleared_by": cleared_by,
        "note": _note(side, call_hit, projected, actual, stat, line_label,
                      cleared_by),
        "model_prob": _num(row.get("model_prob")),
        "confidence": _num(row.get("confidence")),
        # Conviction + epoch inherited from the published angle (pending_results
        # carries them) so the settled receipt can be segmented by grade /
        # pick'em tier and scoped to a model epoch.
        "grade": row.get("grade"),
        "pickem_tier": row.get("pickem_tier"),
        "model_epoch": row.get("model_epoch"),
    }


def _cleared_by(actual: float, line, mode: str) -> float | None:
    """Distance from the number that actually settles the bet: for an at-least
    line the whole count it clears at (2+ needs 2), for an over/under the
    half-line itself. Positive = the over side landed clear."""
    if line is None:
        return None
    ref = prop_line_clear(line, mode) if (mode or "over") == "at_least" \
        else float(line)
    if ref is None:
        return None
    return round(actual - float(ref), 2)


def _note(side: str, call_hit: bool, projected, actual: float, stat: str,
          line_label, cleared_by) -> str:
    """The one-sentence, customer-readable accuracy story. Honest both ways."""
    a = _fmt(actual)
    stat = stat or "of the stat"
    proj = f"Projected {_fmt(projected)} {stat}; " if projected is not None \
        else ""
    called = f"called {line_label}" if line_label else "made the call"
    if side == "NO":
        called = f"faded {line_label}" if line_label else "faded the line"
        verdict = "the fade held" if call_hit else "the fade missed"
        return f"{proj}{called}; he got {a} — {verdict}."
    if call_hit:
        by = f" — cleared by {_fmt(abs(cleared_by))}" if cleared_by is not None \
            else ""
        return f"{proj}{called}; he got {a}{by}."
    by = f" by {_fmt(abs(cleared_by))}" if cleared_by is not None else ""
    return f"{proj}{called}; he got {a} — missed the line{by}."


def _fmt(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{f:g}"


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
