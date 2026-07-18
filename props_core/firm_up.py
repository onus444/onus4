"""The firm-up cutoff — decide every early read ONCE, a fixed window before tip.

Single responsibility: the one timing rule that makes the "early read" stage
genuinely temporary. At ``FIRM_CUTOFF_MINUTES`` before first pitch, any
published angle that a market line never firmed (``calibrated_prob`` still
null) has run out of road: no further input can price it, so it is VOIDED
(invalidated + refunded), never left dangling as a preliminary/unpriced call
at tip and never allowed to reach a graded result.

This is the store-driven backstop to the publish-time ``firm_or_drop``: that
one acts on the cards a rebuild produces while the game is pregame; this one
acts on what is ACTUALLY in the durable feed, on every scan, regardless of
whether the rebuild reproduced the angle or the game has already tipped — so
the guarantee holds even when the publish path doesn't run.

Pure partition over already-stored angle rows: it decides WHICH angle_ids must
be voided. It does not read the book, does not serialize the feed, and knows
nothing sport-specific — the caller supplies ``now`` and does the invalidation.
A firmed angle (``calibrated_prob`` set) is never touched, so the pass is
idempotent and a locked price is never re-opened.
"""

from __future__ import annotations

from core.timefmt import iso_to_epoch

# The hard cutoff: at first_pitch − this many minutes, resolve every outstanding
# early read. Matches the site's early-read display gate (kept in lockstep — if
# this moves, the site's constant moves with it).
FIRM_CUTOFF_MINUTES = 60

# Why an angle was voided at the cutoff — the honest, refund-triggering reason a
# never-priced early read is pulled (surfaced to the buyer via invalidate).
VOID_UNFIRMED = ("no market line firmed this angle by the cutoff — "
                 "voided as an early read")


def cutoff_passed(first_pitch_epoch, now: float,
                  minutes: float = FIRM_CUTOFF_MINUTES) -> bool:
    """Whether ``now`` is at/after ``first_pitch − minutes``. An unparseable /
    missing first pitch never forces the cutoff (fail OPEN on a bad timestamp:
    a good early read is not voided because a clock was wrong)."""
    if first_pitch_epoch is None:
        return False
    return (float(first_pitch_epoch) - float(now)) <= float(minutes) * 60.0


def is_firm_row(row: dict) -> bool:
    """Whether a STORED angle row is market-firmed — a real line calibrated it
    (``calibrated_prob`` set, or the ``firmed_at`` stamp present). The one
    predicate the cutoff, the counts, and the grading guard all read, so
    'firmed' means the same thing everywhere."""
    return (row.get("calibrated_prob") is not None
            or bool(row.get("firmed_at")))


def angles_to_void(rows, now: float, *,
                   minutes: float = FIRM_CUTOFF_MINUTES,
                   first_pitch_of=lambda r: iso_to_epoch(r.get("first_pitch"))
                   ) -> list:
    """The ``angle_id``s that must be voided at the cutoff: every row that is
    still live (not already invalidated) and NOT firmed, whose game is at/after
    the firm-up cutoff. Firmed rows and already-void rows are skipped, so
    re-running voids nothing new (idempotent). Order-preserving."""
    out = []
    for r in rows or []:
        if r.get("invalidated"):
            continue
        if is_firm_row(r):
            continue
        if cutoff_passed(first_pitch_of(r), now, minutes):
            aid = r.get("angle_id")
            if aid is not None:
                out.append(aid)
    return out
