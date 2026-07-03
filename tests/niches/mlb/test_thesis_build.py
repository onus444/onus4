"""classify_build: the ready / pending / empty verdict on a game's angle build.

These pin the "really try, then say something definitive" rules: hold (pending)
while the cast is still resolving, deliver (ready) when it's complete or time's
up, and declare (empty) — never silently — when a real attempt finds nothing."""

from niches.mlb.thesis_build import classify_build, READY, PENDING, EMPTY


def test_cards_with_lineups_is_ready():
    b = classify_build([{"x": 1}], lineups_confirmed=True, minutes_out=45,
                       final_attempt_minutes=20)
    assert b.status == READY and b.is_definitive and b.cards


def test_cards_without_lineups_waits_for_the_full_set():
    # Pitchers priced but lineups not posted and time remains → hold for the full
    # card (the early read covers the wait).
    b = classify_build([{"x": 1}], lineups_confirmed=False, minutes_out=45,
                       final_attempt_minutes=20)
    assert b.status == PENDING and not b.is_definitive


def test_cards_at_last_call_delivers_best_effort():
    b = classify_build([{"x": 1}], lineups_confirmed=False, minutes_out=15,
                       final_attempt_minutes=20)
    assert b.status == READY


def test_no_cards_with_lineups_is_definitive_empty():
    b = classify_build([], lineups_confirmed=True, minutes_out=45,
                       final_attempt_minutes=20)
    assert b.status == EMPTY and b.is_definitive and b.reason


def test_no_cards_early_keeps_trying():
    b = classify_build([], lineups_confirmed=False, minutes_out=45,
                       final_attempt_minutes=20)
    assert b.status == PENDING


def test_no_cards_at_last_call_declares_empty():
    b = classify_build([], lineups_confirmed=False, minutes_out=10,
                       final_attempt_minutes=20)
    assert b.status == EMPTY and b.reason


def test_envelope_is_json_able_record():
    env = classify_build([{"x": 1}], lineups_confirmed=True, minutes_out=30,
                         final_attempt_minutes=20).envelope(123.0)
    assert env == {"status": "ready", "cards": [{"x": 1}], "reason": "",
                   "as_of": 123.0, "lineups_confirmed": True}


def test_build_carries_lineup_confirmation_state():
    # A confirmed-lineup READY build is marked final-worthy; a starters-only
    # last-call build is READY but NOT lineup-confirmed (thin — the publish layer
    # keeps it out of the immutable feed until first pitch).
    confirmed = classify_build([{"x": 1}], lineups_confirmed=True,
                               minutes_out=45, final_attempt_minutes=20)
    assert confirmed.status == "ready" and confirmed.lineups_confirmed is True
    thin = classify_build([{"x": 1}], lineups_confirmed=False,
                          minutes_out=15, final_attempt_minutes=20)
    assert thin.status == "ready" and thin.lineups_confirmed is False
    assert thin.envelope(1.0)["lineups_confirmed"] is False
