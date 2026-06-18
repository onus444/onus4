"""Per-subject online learning — the rolling residual that closes the per-team
learning loop.

Single responsibility: maintain and apply an EWMA of each subject's realized
residual ``(outcome − predicted_prob)``, keyed by ``(niche, subject,
market_type)``. This is the online complement to the batch ``market_learnings``
extraction: it updates the instant a market settles (through a model's
``update_from_outcome`` hook) and is read at the next prediction to nudge the
subject's probability toward what actually happens.

Design notes:
  * Orientation is exact because we learn at settlement, where we unambiguously
    know which side was the *subject* and what we predicted for them. The
    opponent is credited with the mirror residual — a market is one data point
    for BOTH teams.
  * A positive rating means the model UNDER-rates the subject (they win more than
    we say) → shift their probability UP next time; negative means we over-rate.
  * The learning math lives here, not in any niche model. A model only calls
    ``record_settlement`` (to learn) and ``subject_shift`` (to apply). This keeps
    storage and the niches free of the EWMA/orientation/cap logic.

The store is constructed with a ``db`` handle exposing ``_execute(sql, params)``
and ``_query(sql, params)`` — the live ``MarketMemory`` today, the shared
``Database`` core after the store is modularized. It opens no connection of its
own, so it shares the single writer/lock and stays transactionally consistent.
"""

from __future__ import annotations

import time

# How fast the rating tracks new outcomes (higher = more responsive, noisier).
DEFAULT_ALPHA = 0.2
# Settlements before a subject's rating is trusted at full weight when applied.
FULL_TRUST_N = 8


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class SubjectRatingStore:
    """Rolling per-subject residual ratings: learn on settlement, apply on
    predict. Niche-agnostic; every query is scoped by (niche, market_type) so no
    two niches ever share a rating."""

    def __init__(self, db) -> None:
        self._db = db

    # ----------------------------------------------------------------- reads
    def get(self, niche: str, subject: str, market_type: str
            ) -> tuple[float, int]:
        """``(rating, n)`` for one subject, or ``(0.0, 0)`` when unseen."""
        if not subject:
            return (0.0, 0)
        rows = self._db._query(
            "SELECT rating, n FROM subject_ratings "
            "WHERE niche=? AND subject=? AND market_type=?",
            (niche, str(subject), market_type))
        if not rows:
            return (0.0, 0)
        return (float(rows[0]["rating"]), int(rows[0]["n"]))

    def subject_shift(self, niche: str, market_type: str, subject: str,
                      opponent: str, cap: float = 0.05) -> float:
        """The bounded probability shift to apply to the SUBJECT's win
        probability, blending what we've learned about both sides. Each side's
        rating is weighted by how many settlements back it (shrinking toward 0
        when thin), and the net shift is clamped to ``±cap`` so learning nudges
        rather than overrides the sabermetric baseline."""
        rating_s, n_s = self.get(niche, subject, market_type)
        rating_o, n_o = self.get(niche, opponent, market_type)
        w_s = min(1.0, n_s / FULL_TRUST_N)
        w_o = min(1.0, n_o / FULL_TRUST_N)
        shift = rating_s * w_s - rating_o * w_o
        return max(-cap, min(cap, shift))

    # ---------------------------------------------------------------- writes
    def update(self, niche: str, subject: str, market_type: str,
               residual: float, alpha: float = DEFAULT_ALPHA) -> None:
        """Fold one realized residual into a subject's EWMA rating (upsert)."""
        if not subject:
            return
        rating, n = self.get(niche, subject, market_type)
        new_rating = (1.0 - alpha) * rating + alpha * float(residual)
        self._db._execute(
            "INSERT INTO subject_ratings "
            "(niche, subject, market_type, rating, n, last_updated) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(niche, subject, market_type) DO UPDATE SET "
            "rating=excluded.rating, n=excluded.n, "
            "last_updated=excluded.last_updated",
            (niche, str(subject), market_type, new_rating, n + 1, _now_iso()))

    def record_settlement(self, niche: str, market_type: str, subject: str,
                          opponent: str, predicted_prob: float | None,
                          outcome_yes: bool, alpha: float = DEFAULT_ALPHA
                          ) -> None:
        """Learn from one settled market. ``predicted_prob`` is P(subject wins);
        ``outcome_yes`` is whether the subject won. Updates BOTH teams with the
        mirror residual so a single game teaches the model about each side."""
        if predicted_prob is None:
            return
        y = 1.0 if outcome_yes else 0.0
        residual = y - float(predicted_prob)     # subject perspective
        self.update(niche, subject, market_type, residual, alpha)
        # The opponent's residual is the exact mirror: their implied win prob is
        # (1 − predicted_prob) and they won iff the subject lost.
        self.update(niche, opponent, market_type, -residual, alpha)
