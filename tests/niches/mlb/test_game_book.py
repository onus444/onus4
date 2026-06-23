"""The per-game data substrate (game_book): resolve a game's full cast — both
starters' season form and every lineup batter's per-PA rates, plus team K% and
park — once, from the knowledge + matchup accessors. Best-effort: missing
sources degrade to None, never a crash."""

from niches.mlb.game_book import (BatterForm, GameBook, PitcherForm,
                                  build_game_book)
from store.market_memory import MarketMemory


class _FakeAPI:
    def __init__(self):
        self._ids = {"Gerrit Cole": 543037, "Brayan Bello": 678394,
                     "Aaron Judge": 592450, "Juan Soto": 665742}
        self._pitchers = {
            543037: {"K9": 11.0, "HR9": 0.9, "IP": 120, "games_started": 20,
                     "FIP": 3.0, "ERA": 2.8, "season": 2026},
            678394: {"K9": 7.5, "HR9": 1.3, "IP": 90, "games_started": 18,
                     "FIP": 4.1, "ERA": 4.0, "season": 2026},
        }
        self._batters = {
            592450: {"HR": 30, "H": 120, "PA": 400, "season": 2026},
            665742: {"HR": 20, "H": 123, "PA": 410, "season": 2026},
        }
        self._teams = {147: {"bat_k_pct": 0.22}, 111: {"bat_k_pct": 0.19}}
        self._lineup = {
            "confirmed": True,
            "away": {"pitcher_id": 543037, "batting_order": [
                {"player_id": 592450, "name": "Aaron Judge", "order": 2}]},
            "home": {"pitcher_id": 678394, "batting_order": [
                {"player_id": 665742, "name": "Juan Soto", "order": 3}]},
        }

    def get_player_id(self, name):
        return self._ids.get(name)

    def get_pitcher_season_stats(self, pid, season=None):
        return self._pitchers.get(pid)

    def get_batter_season_stats(self, pid, season=None):
        return self._batters.get(pid)

    def get_team_season_stats(self, tid, season=None):
        return self._teams.get(tid)

    def get_game_lineup(self, pk):
        return self._lineup


def _game():
    return {"game_id": 776655, "away_team": "Yankees", "home_team": "Red Sox",
            "away_id": 147, "home_id": 111, "venue": "Fenway Park",
            "game_datetime": "2026-06-21T23:05:00Z",
            "probable_pitcher_away": "Gerrit Cole",
            "probable_pitcher_home": "Brayan Bello"}


def _ctx(api=None):
    mem = MarketMemory(":memory:")
    return {"memory": mem, "mlb_stats_api": api, "pybaseball_source": None}, mem


def test_build_resolves_starters_batters_and_team_context():
    ctx, mem = _ctx(_FakeAPI())
    try:
        gb = build_game_book(_game(), ctx)
    finally:
        mem.close()
    assert gb.game_pk == 776655
    # Starters: full season form in one resolution.
    assert gb.away_starter.name == "Gerrit Cole"
    assert gb.away_starter.player_id == 543037
    assert gb.away_starter.k9 == 11.0 and gb.away_starter.hr9 == 0.9
    assert gb.away_starter.ip_per_start == 6.0     # 120 IP / 20 GS
    assert gb.home_starter.hr9 == 1.3
    # Team strikeout rates resolved once for both sides.
    assert gb.away_team_k_pct == 0.22 and gb.home_team_k_pct == 0.19
    # Park factor falls back to the curated static table (Fenway) even with no
    # pybaseball source wired, so the HR/total-base models keep their environment.
    assert gb.park_factor == 1.02
    # Batters: per-PA rates from the posted lineup.
    assert gb.lineups_confirmed is True
    assert len(gb.away_batters) == 1
    judge = gb.away_batters[0]
    assert judge.name == "Aaron Judge" and judge.order == 2
    assert judge.hr_rate == 0.075                  # 30 HR / 400 PA
    assert judge.hit_rate == 0.30                  # 120 H / 400 PA
    assert gb.home_batters[0].name == "Juan Soto"


def test_opposing_starter_and_batters_for():
    ctx, mem = _ctx(_FakeAPI())
    try:
        gb = build_game_book(_game(), ctx)
    finally:
        mem.close()
    # Away batters (Yankees) face the HOME starter; home batters face the away.
    assert gb.opposing_starter(batter_is_home=False).name == "Brayan Bello"
    assert gb.opposing_starter(batter_is_home=True).name == "Gerrit Cole"
    assert gb.batters_for(is_home=False) == gb.away_batters


def test_round_trips_through_dict():
    ctx, mem = _ctx(_FakeAPI())
    try:
        gb = build_game_book(_game(), ctx)
    finally:
        mem.close()
    restored = GameBook.from_dict(gb.to_dict())
    assert restored.away_starter == gb.away_starter
    assert restored.away_batters == gb.away_batters
    assert isinstance(restored.away_starter, PitcherForm)
    assert isinstance(restored.away_batters[0], BatterForm)


def test_degrades_without_sources():
    # No memory/api at all → empty cast, all-None pitcher form, no crash.
    gb = build_game_book(_game(), {"memory": None, "mlb_stats_api": None})
    assert gb.away_batters == [] and gb.home_batters == []
    assert gb.away_starter.player_id is None
    assert gb.away_starter.name == "Gerrit Cole"   # name still carried
    assert gb.away_starter.resolved is False
    assert gb.lineups_confirmed is False
