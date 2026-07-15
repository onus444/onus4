"""The WNBA board rolls to the current day: a scan shows TODAY's scheduled
games (pre-angles, purchasable false) and ages yesterday's finals out of the
window — driven by the shared core.slate_window rule, published to the feed.

The stub keys its scoreboard by the SAME Central date the niche asks for (via
core.slate_window), so the test is stable across the UTC/Central boundary."""

import time

import niches.basketball.niche as niche_mod
from core.slate_window import scoreboard_date, slate_day
from niches.basketball.niche import WNBANiche
from store.market_memory import MarketMemory

_NOW = time.time()
_TODAY = slate_day(_NOW)                       # Central "today"
_YESTERDAY = slate_day(_NOW - 86400.0)


class _ESPN:
    """A date-addressable scoreboard: yesterday has two FINALS, today has three
    SCHEDULED games. Keyed by the YYYYMMDD Central-date param the slate passes —
    a dateless call returns nothing, proving the niche now asks for a day."""

    def get(self, q):
        if q.get("kind") != "scoreboard":
            return []
        date = q.get("date")
        if date == scoreboard_date(_NOW):         # today
            # Tips at 16:00/17:00/18:00 UTC on today's Central date → all clearly
            # inside today's Central day (11am/12pm/1pm CT).
            return [{"record_type": "game", "game_id": f"990{i}",
                     "game_datetime": f"{_TODAY}T1{6 + i}:00:00Z",
                     "status": "STATUS_SCHEDULED",
                     "home_team": f"Home{i}", "home_team_id": "3",
                     "away_team": f"Away{i}", "away_team_id": "20"}
                    for i in range(3)]
        if date == scoreboard_date(_NOW - 86400.0):   # yesterday
            return [{"record_type": "game", "game_id": f"880{i}",
                     "game_datetime": f"{_YESTERDAY}T18:00:00Z",
                     "status": "STATUS_FINAL",
                     "home_team": f"OldH{i}", "home_team_id": "3",
                     "away_team": f"OldA{i}", "away_team_id": "20"}
                    for i in range(2)]
        return []                                 # dateless / other → nothing

    def get_team_roster(self, tid, sport=None, league=None):
        return {"athletes": []}                   # no rosters → no angles yet

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        return {}


class _Cfg:
    the_odds_api_event_odds_enabled = False
    mlb_marketing_enabled = False


def _niche(monkeypatch, mem):
    monkeypatch.setattr(niche_mod, "get_source",
                        lambda name: _ESPN() if name == "espn_api" else None)
    n = WNBANiche(_Cfg())
    n.memory = mem
    n.normalizers = {}
    return n


def test_board_shows_todays_scheduled_games_not_yesterdays_finals(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        n = _niche(monkeypatch, mem)
        n.due_notifications(_NOW)

        board = mem.system.get_system_state("wnba_live_board")
        ids = {g["game_pk"] for g in board["games"]}
        # Today's three scheduled games are on the board pre-angles...
        assert ids == {9900, 9901, 9902}
        # ...and every yesterday final (880x) has aged out of the live window.
        assert not any(8800 <= i <= 8809 for i in ids)
        for g in board["games"]:
            assert g["state"] == "pregame"
            assert g["theses_status"] == "empty" and g["theses"] == []

        # The published feed snapshot reflects TODAY and the same window.
        snap = mem.system.get_system_state("output_feed_v1_wnba")
        assert snap["sport"] == "wnba"
        assert snap["date_ct"] == slate_day(time.time())
        feed_ids = {g["game_pk"] for g in snap["games"]}
        assert feed_ids == {9900, 9901, 9902}
        for g in snap["games"]:
            assert g["n_angles"] == 0
            assert g["purchasable"] is False
            assert g["results_available"] is False
    finally:
        mem.close()
