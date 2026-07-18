"""The firm-up cutoff makes early reads genuinely temporary: past
first_pitch − 60min, every still-unfirmed angle is voided (never left
preliminary at tip, never gradeable). Pure rule + the grading firmness guard."""

from datetime import datetime, timezone

from props_core.firm_up import (FIRM_CUTOFF_MINUTES, VOID_UNFIRMED,
                                angles_to_void, cutoff_passed, is_firm_row)

_NOW = datetime(2026, 7, 17, 23, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def test_cutoff_is_sixty_minutes_and_fails_open_on_a_bad_timestamp():
    assert FIRM_CUTOFF_MINUTES == 60
    now = _NOW.timestamp()
    tip_90 = (_NOW.replace(hour=_NOW.hour) .timestamp()) + 90 * 60
    tip_45 = now + 45 * 60
    assert cutoff_passed(tip_45, now) is True          # inside 60 → past cutoff
    assert cutoff_passed(tip_90, now) is False         # 90 out → not yet
    assert cutoff_passed(None, now) is False           # bad tip never forces it


def test_is_firm_row_reads_either_stamp():
    assert is_firm_row({"calibrated_prob": 0.6}) is True
    assert is_firm_row({"firmed_at": "2026-07-17T22:00:00Z"}) is True
    assert is_firm_row({"model_prob": 0.6}) is False
    assert is_firm_row({}) is False


def test_angles_to_void_picks_only_live_unfirmed_past_cutoff():
    now = _NOW.timestamp()
    soon = _iso(datetime.fromtimestamp(now + 30 * 60, timezone.utc))   # inside
    later = _iso(datetime.fromtimestamp(now + 120 * 60, timezone.utc))  # outside
    rows = [
        {"angle_id": 1, "first_pitch": soon},                       # void
        {"angle_id": 2, "first_pitch": soon, "calibrated_prob": 0.6},  # firmed
        {"angle_id": 3, "first_pitch": soon, "invalidated": 1},     # already void
        {"angle_id": 4, "first_pitch": later},                      # too early
        {"angle_id": 5, "first_pitch": soon, "firmed_at": "t"},     # firmed
        {"angle_id": 6, "first_pitch": None},                       # bad tip → keep
    ]
    assert angles_to_void(rows, now) == [1]


def test_void_is_idempotent_when_rerun():
    now = _NOW.timestamp()
    soon = _iso(datetime.fromtimestamp(now + 30 * 60, timezone.utc))
    rows = [{"angle_id": 1, "first_pitch": soon}]
    ids = angles_to_void(rows, now)
    assert ids == [1]
    # After voiding, the row comes back invalidated → the next pass skips it.
    rows[0]["invalidated"] = 1
    assert angles_to_void(rows, now) == []


def test_void_reason_is_human_and_mentions_the_cutoff():
    assert "cutoff" in VOID_UNFIRMED and "early read" in VOID_UNFIRMED


# ------------------------------------------------------- store-driven sweep
from store.market_memory import MarketMemory                          # noqa: E402


class _Cfg:
    pass


def _publish(mem, *, pk, first_pitch, firm, sport="mlb"):
    from output_feed.publisher import publish_game_angles
    card = {"game_pk": pk, "player": f"P{pk}", "player_id": pk,
            "player_team": "X", "market_type": "player_strikeouts",
            "side": "YES", "line": 5.5, "threshold_mode": "at_least",
            "line_label": "6+ Ks", "headline": "h", "model_prob": 0.6,
            "confidence": 0.6, "reasons": ["r"]}
    if firm:
        card["calibrated_prob"] = 0.61
    publish_game_angles(mem, {"home_team": "H", "away_team": "A",
                              "game_datetime": first_pitch}, [card],
                        final=True, sport=sport)


def test_sweep_voids_unfirmed_past_cutoff_and_spares_firmed_and_far():
    from props_core.firm_up_sweep import run_firm_up_sweep
    mem = MarketMemory(":memory:")
    try:
        now = _NOW.timestamp()
        soon = _iso(datetime.fromtimestamp(now + 30 * 60, timezone.utc))
        far = _iso(datetime.fromtimestamp(now + 180 * 60, timezone.utc))
        _publish(mem, pk=1, first_pitch=soon, firm=False)   # inside cutoff, void
        _publish(mem, pk=2, first_pitch=soon, firm=True)    # firmed, spared
        _publish(mem, pk=3, first_pitch=far, firm=False)    # 3h out, spared

        assert run_firm_up_sweep(mem, _Cfg(), now, sport="mlb") == 1
        live = {r["game_pk"]: r for r in mem.output_feed.recent()
                if not r["invalidated"]}
        assert set(live) == {2, 3}                      # only the unfirmed-near died
        dead = next(r for r in mem.output_feed.angles_for_game(1))
        assert dead["invalidated"] and "cutoff" in dead["invalidated_reason"]

        # Idempotent: a second pass voids nothing new.
        assert run_firm_up_sweep(mem, _Cfg(), now, sport="mlb") == 0
    finally:
        mem.close()


def test_grading_guard_never_grades_an_unfirmed_or_voided_angle():
    """Invariant B: a settled ledger row whose feed angle is unfirmed (or since
    voided) never surfaces as a gradeable pending result."""
    from output_feed.publisher import publish_game_angles
    mem = MarketMemory(":memory:")
    try:
        now = _NOW.timestamp()
        soon = _iso(datetime.fromtimestamp(now + 30 * 60, timezone.utc))
        # An UNFIRMED angle linked to a settled ledger row.
        mem.mlb_thesis.record({"game_pk": 9, "player": "P9", "player_id": 9,
                               "market_type": "player_strikeouts", "side": "YES",
                               "line": 5.5, "threshold_mode": "at_least",
                               "model_prob": 0.6, "confidence": 0.6,
                               "expected_value": 6.0,
                               "expected_stat": "strikeouts"})
        led = mem.mlb_thesis.pending_for_game(9)[0]
        publish_game_angles(mem, {"home_team": "H", "away_team": "A",
                                  "game_datetime": soon},
                            [{"game_pk": 9, "player": "P9", "player_id": 9,
                              "player_team": "X",
                              "market_type": "player_strikeouts", "side": "YES",
                              "line": 5.5, "threshold_mode": "at_least",
                              "headline": "h", "model_prob": 0.6,
                              "confidence": 0.6, "reasons": ["r"]}],
                            final=True, sport="mlb")
        mem.mlb_thesis.settle(led["id"], True, 7.0)
        # Even settled, the unfirmed angle is not gradeable.
        assert mem.output_feed.pending_results(sport="mlb") == []
    finally:
        mem.close()
