"""core.slate_window — the sport-agnostic day-rollover / board-windowing rule:
today's Central date advances at the day boundary, today's scheduled games are
in the window pre-angles, prior-day finals age out, live spillover stays."""

from datetime import datetime, timezone

from core.slate_window import (game_central_day, scoreboard_date, slate_day,
                               window)


def _epoch(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp()


def _state(game):
    return game.get("_state", "pregame")


# --------------------------------------------------------------- the day
def test_slate_day_is_central_and_advances_at_the_boundary():
    # 04:00 UTC on Jul 15 is 23:00 CDT on Jul 14 — still the 14th in Central.
    assert slate_day(_epoch(2026, 7, 15, 4, 0)) == "2026-07-14"
    # 06:00 UTC (01:00 CDT) has crossed Central midnight → the 15th.
    assert slate_day(_epoch(2026, 7, 15, 6, 0)) == "2026-07-15"


def test_scoreboard_date_is_bare_yyyymmdd():
    assert scoreboard_date(_epoch(2026, 7, 15, 18, 0)) == "20260715"


def test_game_central_day_parses_iso_and_z():
    # A 15:00Z tip is 10:00 CDT the same calendar day.
    assert game_central_day("2026-07-15T15:00:00Z") == "2026-07-15"
    # A 00:30Z tip (a 7:30pm CDT start the evening before) is the prior day.
    assert game_central_day("2026-07-15T00:30:00Z") == "2026-07-14"
    assert game_central_day(None) is None
    assert game_central_day("not-a-date") is None


# ------------------------------------------------------------ the window
def _game(gid, dt, state="pregame"):
    return {"game_id": gid, "game_datetime": dt, "_state": state}


def test_todays_scheduled_games_are_in_the_window_pre_angles():
    # 4am-local view: today's three scheduled games (11am, 12pm, 7pm CT) all
    # belong in the window even though none has angles/started yet.
    today = "2026-07-15"
    games = [_game("A", "2026-07-15T16:00:00Z"),   # 11am CT
             _game("B", "2026-07-15T17:00:00Z"),   # 12pm CT
             _game("C", "2026-07-16T00:00:00Z")]   # 7pm CT
    kept = window(games, today_iso=today, state_of=_state)
    assert {g["game_id"] for g in kept} == {"A", "B", "C"}


def test_prior_day_finals_age_out():
    today = "2026-07-15"
    games = [_game("YESTERDAY", "2026-07-14T23:00:00Z", state="final"),
             _game("TODAY", "2026-07-15T16:00:00Z")]
    kept = window(games, today_iso=today, state_of=_state)
    assert {g["game_id"] for g in kept} == {"TODAY"}      # yesterday dropped


def test_todays_finished_game_stays_in_the_window():
    # A game that finished earlier TODAY is still today's game (recap in-window).
    today = "2026-07-15"
    games = [_game("EARLY", "2026-07-15T16:00:00Z", state="final")]
    assert [g["game_id"] for g in
            window(games, today_iso=today, state_of=_state)] == ["EARLY"]


def test_live_spillover_from_yesterday_stays():
    # A game that tipped 7:30pm CT yesterday and is still live past midnight.
    today = "2026-07-15"
    games = [_game("SPILL", "2026-07-15T00:30:00Z", state="live")]
    assert [g["game_id"] for g in
            window(games, today_iso=today, state_of=_state)] == ["SPILL"]


def test_prior_day_unplayed_scheduled_leftover_ages_out():
    today = "2026-07-15"
    games = [_game("STALE", "2026-07-14T23:00:00Z", state="pregame")]
    assert window(games, today_iso=today, state_of=_state) == []
