"""MLB schedule cross-validation: authoritative home/away + mismatch detection."""

from __future__ import annotations

from niches.mlb.schedule_resolver import (
    MATCHED,
    MISMATCH,
    NOT_PUBLISHED,
    MLBScheduleResolver,
)


class _FakeAPI:
    def __init__(self, games):
        self._games = games

    def get_schedule(self, start, end=None):
        return list(self._games)


# NYY (147) at LAD (119) on 2026-06-18.
def _game(date, home_id, away_id, venue="Dodger Stadium"):
    return {"game_id": 1, "game_date": date, "game_datetime": f"{date}T02:10:00Z",
            "home_id": home_id, "away_id": away_id, "venue": venue}


def test_matched_returns_authoritative_home_away():
    api = _FakeAPI([_game("2026-06-18", home_id=119, away_id=147)])
    res = MLBScheduleResolver(api).resolve("2026-06-18", 147, 119)
    assert res.status == MATCHED and res.matched
    assert res.home_id == 119 and res.away_id == 147
    assert res.venue == "Dodger Stadium"


def test_matched_within_one_day_window_handles_off_by_one():
    # Ticker says the 18th; the API has the game on the 19th (UTC/local skew).
    api = _FakeAPI([_game("2026-06-19", home_id=119, away_id=147)])
    res = MLBScheduleResolver(api).resolve("2026-06-18", 147, 119)
    assert res.matched and res.home_id == 119


def test_published_slate_without_pairing_is_mismatch():
    # The target date IS published, but our pairing isn't on it → wrong game.
    api = _FakeAPI([_game("2026-06-18", home_id=111, away_id=147)])  # NYY @ BOS
    res = MLBScheduleResolver(api).resolve("2026-06-18", 147, 119)
    assert res.status == MISMATCH and not res.matched


def test_empty_schedule_is_not_published_not_mismatch():
    res = MLBScheduleResolver(_FakeAPI([])).resolve("2026-06-18", 147, 119)
    assert res.status == NOT_PUBLISHED


def test_neighbor_only_slate_is_not_published():
    # Only date-1 is published (not the target date) → far-future gap, not a
    # contradiction; must not abstain.
    api = _FakeAPI([_game("2026-06-17", home_id=120, away_id=121)])
    res = MLBScheduleResolver(api).resolve("2026-06-18", 147, 119)
    assert res.status == NOT_PUBLISHED


def test_no_api_degrades_to_not_published():
    assert MLBScheduleResolver(None).resolve("2026-06-18", 147, 119).status \
        == NOT_PUBLISHED


def test_api_error_degrades_to_not_published():
    class _Boom:
        def get_schedule(self, start, end=None):
            raise RuntimeError("api down")

    res = MLBScheduleResolver(_Boom()).resolve("2026-06-18", 147, 119)
    assert res.status == NOT_PUBLISHED


def test_missing_inputs_degrade_to_not_published():
    api = _FakeAPI([_game("2026-06-18", 119, 147)])
    assert MLBScheduleResolver(api).resolve(None, 147, 119).status \
        == NOT_PUBLISHED
    assert MLBScheduleResolver(api).resolve("2026-06-18", None, 119).status \
        == NOT_PUBLISHED
