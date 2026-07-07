"""Classify a game's angle build: ready / pending / empty — and why.

Single responsibility: decide, from an already-built result (the angle cards + the
cast's resolution state + minutes to first pitch), whether a game's angles are

  * ``ready``   — deliver them now,
  * ``pending`` — not in yet (lineups/season data still resolving); retry next
                  scan, keep showing the early read, declare nothing, or
  * ``empty``   — a real attempt produced no data-backed angle; declare "no
                  angles" with the reason and stop retrying.

It owns NO data access and NO prop math — it only interprets a result the niche
hands it, so "are we done, and what do we say?" lives in exactly one place and is
trivially unit-testable. The niche caches only a *definitive* build (ready/empty)
and retries the rest, which is what makes a mid-day start keep genuinely trying a
coming-up game instead of giving up or declaring no-angles prematurely.
"""

from __future__ import annotations

from dataclasses import dataclass, field

READY = "ready"
PENDING = "pending"
EMPTY = "empty"


@dataclass(frozen=True)
class ThesisBuild:
    """The verdict on one game's angle build."""
    status: str
    cards: list = field(default_factory=list)
    reason: str = ""
    # Whether the cast was resolved from CONFIRMED lineups (vs starters-only at
    # last call). The publish layer reads this to keep a thin, pre-lineup build
    # out of the immutable feed until lineups post or first pitch is imminent.
    lineups_confirmed: bool = False
    # EVERY gate-passed card, regardless of the ready/pending/empty verdict — the
    # substrate for the EARLY (preliminary) publish. When a game is still pending
    # on lineups, ``cards`` is empty (the delivered card must be the complete set)
    # but ``all_cards`` still carries the lineup-independent pitcher-strikeout
    # angles, which are publishable early. Always equals ``cards`` for a ready
    # build.
    all_cards: list = field(default_factory=list)
    # The game's resolved probable-starter names — the ground truth for buyer-
    # protection invalidation (a published pitcher angle whose starter is no
    # longer one of these was scratched / swapped).
    starters: tuple = ()

    def __post_init__(self) -> None:
        # Invariant: ``all_cards`` carries at least what ``cards`` does. A build
        # constructed directly with only ``cards`` (a ready build) back-fills it,
        # so the early-publish path always sees the gate-passed cards.
        if not self.all_cards and self.cards:
            object.__setattr__(self, "all_cards", list(self.cards))

    @property
    def is_definitive(self) -> bool:
        """Ready or empty — a final answer worth caching (pending is not)."""
        return self.status in (READY, EMPTY)

    def envelope(self, as_of: float) -> dict:
        """The JSON-able cache record the dashboard + delivery layer read."""
        return {"status": self.status, "cards": list(self.cards),
                "reason": self.reason, "as_of": as_of,
                "lineups_confirmed": bool(self.lineups_confirmed)}


def classify_build(cards: list, *, lineups_confirmed: bool, minutes_out: float,
                   final_attempt_minutes: float,
                   starters: tuple = ()) -> ThesisBuild:
    """Turn a raw build into a verdict.

    The rules, in order:
      * Have angles AND (lineups are posted OR we're at the last-call threshold)
        → ``ready`` (the full card, or a best-effort one when time's up).
      * Have angles but lineups aren't posted yet and there's still time → keep
        ``pending`` so the delivered card is the COMPLETE set (the early read
        covers the wait), rather than a starters-only card we can't update.
      * No angles + lineups posted → ``empty``: the cast is as resolved as it
        gets and nothing cleared — a genuine "no angles", stated plainly.
      * No angles + last call reached → ``empty``: lineups/data never arrived in
        time; say so rather than retry forever.
      * Otherwise → ``pending``: still early, still resolving.

    ``all_cards`` carries every gate-passed card on EVERY verdict (the early-
    publish substrate) even when ``cards`` is withheld from a pending build;
    ``starters`` rides through for buyer-protection invalidation."""
    all_cards = list(cards or [])
    starters = tuple(starters)
    last_call = minutes_out <= final_attempt_minutes
    if cards:
        if lineups_confirmed or last_call:
            return ThesisBuild(READY, cards,
                               lineups_confirmed=lineups_confirmed,
                               all_cards=all_cards, starters=starters)
        return ThesisBuild(PENDING, reason="starters priced; awaiting lineups "
                                           "for the full card",
                           all_cards=all_cards, starters=starters)
    if lineups_confirmed:
        return ThesisBuild(EMPTY, reason="lineups posted, but no player has a "
                                         "data-backed angle worth calling",
                           lineups_confirmed=True, all_cards=all_cards,
                           starters=starters)
    if last_call:
        return ThesisBuild(EMPTY, reason="no lineups or usable data by first "
                                         "pitch — nothing to call",
                           all_cards=all_cards, starters=starters)
    return ThesisBuild(PENDING, reason="awaiting lineups / season data",
                       all_cards=all_cards, starters=starters)
