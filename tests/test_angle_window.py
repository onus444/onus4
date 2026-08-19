"""A game's angle window opens at first pitch minus the sport's delivery lead,
computed in ONE place so the engine's gate and the site's "come back at" can
never disagree.

Why it matters: the board is legitimately empty for hours before a game, and an
open-ended "angles in the oven" reads as a stall. Naming the time turns silence
into an answer — but only if it's the same boundary the delivery gate uses.
"""

from core.angle_window import opens_at


def test_opens_a_lead_before_first_pitch():
    """The published time is exactly first pitch minus the lead — the same
    boundary in_delivery_window enforces (MLB's 240 min)."""
    assert opens_at("2026-08-12T17:10:00Z", 240) == "2026-08-12T13:10:00Z"


def test_naive_timestamp_is_read_as_utc():
    """Feed timestamps occasionally arrive without a zone; they're UTC, matching
    core.slate_window's tolerance — never silently shifted by server local time."""
    assert opens_at("2026-08-12T17:10:00", 240) == "2026-08-12T13:10:00Z"


def test_offset_timestamp_is_normalized_to_utc():
    """A zoned start time still yields one canonical UTC instant, so the site
    renders the same moment wherever it runs."""
    assert opens_at("2026-08-12T12:10:00-05:00", 240) == "2026-08-12T13:10:00Z"


def test_missing_pieces_yield_no_claim():
    """No start time or no configured lead means we say NOTHING. A wrong
    'come back at' is worse than an honest silence — never guess a time."""
    assert opens_at(None, 240) is None
    assert opens_at("", 240) is None
    assert opens_at("not-a-date", 240) is None
    assert opens_at("2026-08-12T17:10:00Z", None) is None


def test_zero_lead_opens_at_first_pitch():
    """A sport that publishes only at start time is expressible — the rule holds
    at the boundary rather than special-casing it."""
    assert opens_at("2026-08-12T17:10:00Z", 0) == "2026-08-12T17:10:00Z"
