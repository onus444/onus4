"""The light per-game 'early read': both starters' season form + team context +
park, with no lineup fetch. Best-effort — missing sources degrade to None."""

from niches.mlb.game_preview import build_game_preview
from store.market_memory import MarketMemory


class _FakeAPI:
    def __init__(self):
        self._ids = {"Gerrit Cole": 543037, "Brayan Bello": 678394}
        self._pitchers = {
            543037: {"K9": 11.0, "HR9": 0.9, "IP": 120, "games_started": 20,
                     "FIP": 3.0, "ERA": 2.8},
            678394: {"K9": 7.5, "HR9": 1.3, "ERA": 4.0, "FIP": 4.1},
        }
        self._teams = {147: {"win_pct": 0.58, "ops": 0.760, "era": 3.6,
                             "bat_k_pct": 0.22, "recent_form_last_10": "6-4"},
                       111: {"win_pct": 0.49, "ops": 0.720, "era": 4.1,
                             "bat_k_pct": 0.24, "recent_form_last_10": "4-6"}}

    def get_player_id(self, name):
        return self._ids.get(name)

    def get_pitcher_season_stats(self, pid, season=None):
        return self._pitchers.get(pid)

    def get_team_season_stats(self, tid, season=None):
        return self._teams.get(tid)

    # Notably NO get_game_lineup — the early read must not need it.


def _game():
    return {"game_id": 55, "away_team": "Yankees", "home_team": "Red Sox",
            "away_id": 147, "home_id": 111, "venue": "Fenway Park",
            "probable_pitcher_away": "Gerrit Cole",
            "probable_pitcher_home": "Brayan Bello"}


def test_preview_resolves_starters_and_team_form():
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    try:
        p = build_game_preview(_game(), ctx)
    finally:
        mem.close()
    assert p["game_pk"] == 55
    assert p["away_starter"]["name"] == "Gerrit Cole"
    assert p["away_starter"]["k9"] == 11.0 and p["away_starter"]["era"] == 2.8
    assert p["home_starter"]["hr9"] == 1.3
    assert p["away_form"]["win_pct"] == 0.58 and p["away_form"]["ops"] == 0.760
    assert p["home_form"]["recent_form_last_10"] == "4-6"
    assert p["park_factor"] == 1.02        # static table (Fenway) — never dark


def test_preview_degrades_without_sources():
    p = build_game_preview(_game(), {"memory": None, "mlb_stats_api": None})
    assert p["away_starter"]["name"] == "Gerrit Cole"   # name still carried
    assert p["away_starter"].get("k9") is None
    assert p["away_form"] == {}
