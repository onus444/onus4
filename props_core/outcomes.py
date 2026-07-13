"""Generic prop-outcome semantics — did the lean win, did the event happen.

Single responsibility: the two sport-agnostic rules every props sport shares.
``thesis_won`` applies the over/at-least threshold semantics to an actual stat
and honors the BACK/FADE side; ``event_occurred`` recovers whether the prop
EVENT happened from an already-settled ledger row (the inverse read the
calibration and baseline learners share). What stat settles a market — the
box-score mapping — is each sport's own job (``niches/*/thesis_outcomes.py``);
these rules never look inside a box score.
"""

from __future__ import annotations


def thesis_won(side: str, line, threshold_mode: str,
               actual: float | None) -> bool | None:
    """Whether the thesis's lean was right. The YES 'event' is the over /
    at-least happening; a BACK (side=YES) thesis wins when it does, a FADE
    (side=NO) wins when it doesn't. None when the actual or line is missing."""
    if actual is None or line is None:
        return None
    try:
        line = float(line)
    except (TypeError, ValueError):
        return None
    if (threshold_mode or "over") == "at_least":
        event = actual >= line
    else:
        event = actual > line
    return event if str(side).upper() == "YES" else (not event)


def event_occurred(row: dict) -> int | None:
    """For an ALREADY-settled ledger row, recover whether the prop EVENT happened
    (the over / at-least came in) from the stored win/loss and side — the
    inverse of ``thesis_won``. A YES lean's win means the event happened; a NO
    lean's win means it didn't. ``1`` / ``0`` / ``None`` (unsettled). The single
    rule the calibration and baseline learners both read, so 'did it happen' is
    defined once."""
    outcome = row.get("outcome")
    if outcome is None:
        return None
    return int(outcome) if str(row.get("side")).upper() == "YES" \
        else 1 - int(outcome)
