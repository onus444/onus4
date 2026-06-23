"""MLBSlate.games(): only the current CENTRAL day's games, fetched as a single
date — it must not roll to tomorrow's slate when UTC ticks past midnight in the
evening (the bug that wiped the 22nd and showed the 23rd/24th)."""

from datetime import datetime
from zoneinfo import ZoneInfo

from niches.mlb.slate import MLBSlate

CENTRAL = ZoneInfo("America/Chicago")


class _RecordingAPI:
    def __init__(self, games=None):
        self.calls = []
        self._games = games or []

    def get_schedule(self, start, end=None):
        self.calls.append((start, end))
        return self._games


def _epoch(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=CENTRAL).timestamp()


def test_games_fetches_single_central_date():
    api = _RecordingAPI()
    # 9 PM Central Jun 22 → 02:00 UTC Jun 23 (UTC has already rolled over).
    MLBSlate(api, now_fn=lambda: _epoch(2026, 6, 22, 21, 0)).games()
    assert api.calls == [("2026-06-22", None)]    # Central date, one day only


def test_games_does_not_roll_to_next_utc_day_in_evening():
    api = _RecordingAPI()
    # 11:30 PM Central Jun 22 → 04:30 UTC Jun 23 — still TODAY for the operator.
    MLBSlate(api, now_fn=lambda: _epoch(2026, 6, 22, 23, 30)).games()
    assert api.calls[0][0] == "2026-06-22"


def test_games_rolls_at_central_midnight():
    api = _RecordingAPI()
    MLBSlate(api, now_fn=lambda: _epoch(2026, 6, 23, 0, 30)).games()
    assert api.calls[0][0] == "2026-06-23"        # past Central midnight → next day


def test_games_caches_within_a_scan():
    api = _RecordingAPI(games=[{"game_id": 1}])
    slate = MLBSlate(api, now_fn=lambda: _epoch(2026, 6, 22, 13, 0))
    assert slate.games() == [{"game_id": 1}]
    slate.games()
    assert len(api.calls) == 1                     # fetched once, then cached


def test_games_empty_without_api():
    assert MLBSlate(mlb_api=None).games() == []
