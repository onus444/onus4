"""Human-readable meaning of a market's YES/NO sides.

The bot reasons in contract terms: every probability is ``P(YES)`` on the
specific Kalshi ticker, and YES is whatever the ticker's subject is (for an MLB
``...COLCHC-COL`` ticker, YES = Colorado wins). That contract framing is correct
but opaque to a human reading Discord or the dashboard — "Settled NO" on a
"Colorado vs Chicago" title reads as "NO of what?".

This module is the single, niche-agnostic vocabulary for naming those sides.
A niche owns the semantics (it knows that ``subject_team=COL`` means
"Colorado Rockies win") and produces an :class:`OutcomeLabels`; reporting and the
dashboard only render the strings. No niche knowledge leaks into the renderers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class OutcomeLabels:
    """What the YES and NO sides of a market mean in plain language.

    ``subject`` is the short handle for the YES side (e.g. ``"COL"``) for compact
    rendering; ``yes``/``no`` are full clauses ("Colorado Rockies win" / "...do
    not win"). ``subject`` is None and the clauses fall back to bare "YES"/"NO"
    when the niche can't name a subject for this market shape.
    """

    subject: Optional[str]
    yes: str
    no: str

    def for_direction(self, direction: str) -> str:
        """The clause matching a committed direction string ("YES"/"NO")."""
        return self.yes if str(direction).upper() == "YES" else self.no

    def for_outcome(self, outcome_yes: bool) -> str:
        """The clause matching a resolved market outcome."""
        return self.yes if outcome_yes else self.no


def default_outcome_labels(subject_a: Optional[str]) -> OutcomeLabels:
    """Generic labels from the YES-side subject alone — the base-niche behavior.

    YES = the first participant wins; this holds across niches whose discovery
    writes the YES subject as ``team_a``/``player_a``/``subject_a``. Niches with
    richer naming (canonical team names, series-vs-game verbs) override
    :meth:`Niche.outcome_labels_from_metadata`.
    """
    if subject_a:
        return OutcomeLabels(subject=str(subject_a),
                             yes=f"{subject_a} wins",
                             no=f"{subject_a} does not win")
    return OutcomeLabels(subject=None, yes="YES", no="NO")
