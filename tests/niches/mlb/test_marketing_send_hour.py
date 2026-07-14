"""The scheduled batch's once-a-day check normally starts at the configured
fixed hour (11am CT) — but a sport whose slate tips off earlier (WNBA, and
later NBA) needs to be checked with time to spare, not left waiting on a clock
hour tuned for MLB's afternoon/evening games. ``_send_hour_ct`` reads today's
earliest game straight off the ``{sport}_live_board`` state every niche already
publishes each scan (so it's known long before any angle exists), and pulls the
check earlier — never later — when that's warranted.

This is OPT-IN per sport via ``{sport}_marketing_lead_hours`` (set for WNBA in
GlobalConfig, unset for MLB) — never a sport-name branch in pack.py itself. A
sport that hasn't opted in (MLB, always, by default) gets the exact old
fixed-hour gate: byte-identical behavior, guaranteed, with no live board
required at all — the same as any bare config stand-in a test hands it."""

from datetime import datetime, timezone

from niches.mlb.marketing.pack import (_earliest_tip_hour_ct, _send_hour_ct,
                                       due_marketing)
from output_feed.schema import angle_row
from store.market_memory import MarketMemory


class _Cfg:
    pass                       # cfg_get falls back to defaults for every knob
                               # (no lead-hours knob set → dynamic pull is off)


class _WnbaCfg:
    # Mirrors GlobalConfig's WNBA opt-in default.
    wnba_marketing_lead_hours = 3.0


def _board(memory, sport, games):
    memory.system.set_system_state(f"{sport}_live_board",
                                   {"as_of": 0, "games": games})


def _card(pk, player, mtype="wnba_player_points"):
    return {"game_pk": pk, "player": player, "player_id": 1, "player_team": "X",
            "market_type": mtype, "side": "OVER", "line": 14.5,
            "line_label": "15+ pts", "confidence": 0.74, "strength": "strong",
            "market_verdict": "+EV", "grade": "prime", "headline": "h",
            "reasons": ["x"]}


def test_no_live_board_falls_back_to_the_fixed_hour():
    mem = MarketMemory(":memory:")
    try:
        assert _earliest_tip_hour_ct(mem, "wnba") is None
        assert _send_hour_ct(mem, _WnbaCfg(), "wnba") == 11.0
    finally:
        mem.close()


def test_mlb_never_pulls_the_hour_earlier_lead_hours_not_set():
    mem = MarketMemory(":memory:")
    try:
        # Even an early-looking MLB "morning" game can't pull the hour earlier:
        # MLB has no mlb_marketing_lead_hours set (bare _Cfg), so the dynamic
        # path is off entirely and the live board is never even consulted —
        # zero behavior change for MLB, guaranteed by construction, not by luck
        # of what today's slate happens to look like.
        _board(mem, "mlb", [{"game_pk": 1,
                             "game_datetime": "2026-07-09T13:00:00Z"}])  # 8am CT
        assert _send_hour_ct(mem, _Cfg(), "mlb") == 11.0
    finally:
        mem.close()


def test_wnba_morning_slate_pulls_the_check_hour_earlier():
    mem = MarketMemory(":memory:")
    try:
        # A 10:00am CT tip (15:00Z) minus the configured 3h lead = 7:00am CT.
        _board(mem, "wnba", [{"game_pk": 1,
                              "game_datetime": "2026-07-14T15:00:00Z"},
                             {"game_pk": 2,
                              "game_datetime": "2026-07-14T23:00:00Z"}])
        assert _earliest_tip_hour_ct(mem, "wnba") == 10.0
        assert _send_hour_ct(mem, _WnbaCfg(), "wnba") == 7.0
    finally:
        mem.close()


def test_send_hour_never_pulled_before_the_floor():
    mem = MarketMemory(":memory:")
    try:
        # A hypothetical 6am tip (11:00Z) minus 3h lead would be 3am — clamped
        # to the 6am floor rather than checking in the middle of the night.
        _board(mem, "wnba", [{"game_pk": 1,
                              "game_datetime": "2026-07-14T11:00:00Z"}])
        assert _send_hour_ct(mem, _WnbaCfg(), "wnba") == 6.0
    finally:
        mem.close()


def test_due_marketing_fires_before_11am_for_an_early_wnba_slate():
    mem = MarketMemory(":memory:")
    try:
        _board(mem, "wnba", [{"game_pk": 10,
                              "game_datetime": "2026-07-14T15:00:00Z"}])
        for pk, player in ((10, "Ace"), (11, "Deuce")):
            mem.output_feed.append(angle_row(
                _card(pk, player),
                {"home_team": "H", "away_team": "A",
                 "game_datetime": "2026-07-14T15:00:00Z"},
                date_ct="2026-07-14", published_at="2026-07-14T13:00:00Z",
                sport="wnba", stage="final"))
        # 8:00am CT — before the OLD fixed 11am hour, but after the dynamic
        # 7am gate the early tip-off earns.
        eight_am_ct = datetime(2026, 7, 14, 13, 0, 0,
                               tzinfo=timezone.utc).timestamp()
        specs = due_marketing(mem, _WnbaCfg(), eight_am_ct, sport="wnba")
        assert specs and "THREAD OPENER" in specs[0]["content"]
    finally:
        mem.close()
