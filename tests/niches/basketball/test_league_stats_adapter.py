"""LeagueStats adapter: official opponent tables → stat env; the ESPN box-total
fallback accumulates each final ONCE (persistent cache) and computes allowed-
per-game from the other side's totals; usage/base reads flatten by name."""

import niches.basketball.league_stats as ls_mod
from niches.basketball.league import WNBA
from niches.basketball.league_stats import LeagueStats
from niches.basketball.stat_env import stat_opponent_factor
from store.market_memory import MarketMemory


class _Data:
    """Two finals; box totals per game keyed by team id."""

    def __init__(self):
        self.fetches = []

    def box_team_totals(self, gid):
        self.fetches.append(gid)
        return {
            "g1": {3: {"pts": 90, "reb": 40, "ast": 22, "fg3m": 9},
                   20: {"pts": 70, "reb": 30, "ast": 15, "fg3m": 5}},
            "g2": {3: {"pts": 84, "reb": 38, "ast": 20, "fg3m": 8},
                   5: {"pts": 80, "reb": 26, "ast": 18, "fg3m": 7}},
        }.get(gid, {})


def _finals():
    return [
        {"game_id": "g1", "home_team_id": 3, "away_team_id": 20,
         "home_team": "Atlanta Dream", "away_team": "Los Angeles Sparks",
         "home_score": 90, "away_score": 70},
        {"game_id": "g2", "home_team_id": 3, "away_team_id": 5,
         "home_team": "Atlanta Dream", "away_team": "Dallas Wings",
         "home_score": 84, "away_score": 80},
    ]


def test_espn_fallback_accumulates_once_and_prices_allowed(monkeypatch):
    monkeypatch.setattr(ls_mod, "get_source", lambda name: None)  # APIs dark
    mem = MarketMemory(":memory:")
    try:
        stats = LeagueStats(WNBA, mem)
        data = _Data()
        env = stats.stat_env(data, _finals())
        # Dream allowed = what Sparks (g1) and Wings (g2) collected vs them.
        dream = env["allowed"]["atlanta dream"]
        assert dream["reb"] == 28.0            # (30 + 26) / 2
        assert dream["pts"] == 75.0            # (70 + 80) / 2, from SCORES
        assert env["gp"]["atlanta dream"] == 2
        # Sparks allowed = the Dream's g1 line, one game.
        assert env["allowed"]["los angeles sparks"]["reb"] == 40.0
        # A second build fetches NOTHING new — each final is cached once ever.
        n = len(data.fetches)
        stats2 = LeagueStats(WNBA, mem)
        stats2.stat_env(data, _finals())
        assert len(data.fetches) == n
    finally:
        mem.close()


def test_team_base_falls_back_to_espn_box_cache(monkeypatch):
    # The stats API is dark (the Railway reality) → team_base comes from the
    # SAME persistent box cache, each side's OWN totals — so per-stat usage
    # denominators (rebounds/assists/threes) still work in production.
    monkeypatch.setattr(ls_mod, "get_source", lambda name: None)
    mem = MarketMemory(":memory:")
    try:
        stats = LeagueStats(WNBA, mem)
        # 3 games so the fallback's own gp floor is met for the Dream.
        finals = _finals() + [
            {"game_id": "g3", "home_team_id": 3, "away_team_id": 20,
             "home_team": "Atlanta Dream", "away_team": "Los Angeles Sparks",
             "home_score": 88, "away_score": 82}]

        class _Data3(_Data):
            def box_team_totals(self, gid):
                if gid == "g3":
                    return {3: {"pts": 88, "reb": 36, "ast": 24, "fg3m": 10},
                            20: {"pts": 82, "reb": 31, "ast": 17, "fg3m": 6}}
                return super().box_team_totals(gid)

        stats.stat_env(_Data3(), finals)          # warms the box cache
        base = stats.team_base()
        assert base["atlanta dream"]["reb"] == 38.0     # (40+38+36)/3
        assert base["atlanta dream"]["pts"] == 87.33    # scores, not sums
        # A team under the gp floor is absent (no invented denominator).
        assert "dallas wings" not in base
    finally:
        mem.close()


def test_official_table_wins_when_api_is_warm(monkeypatch):
    class _Stats:
        def get(self, q):
            if q.get("kind") == "team_opponent":
                return [{"TEAM_NAME": "Atlanta Dream", "GP": 12,
                         "OPP_PTS": 88.0, "OPP_REB": 39.0, "OPP_AST": 21.0,
                         "OPP_FG3M": 9.5},
                        {"TEAM_NAME": "Seattle Storm", "GP": 12,
                         "OPP_PTS": 76.0, "OPP_REB": 29.0, "OPP_AST": 17.0,
                         "OPP_FG3M": 6.5}]
            if q.get("kind") == "team_base":
                return [{"TEAM_NAME": "Atlanta Dream", "PTS": 82.0,
                         "REB": 33.0, "AST": 19.0, "FG3M": 7.5}]
            if q.get("kind") == "player_advanced":
                return [{"PLAYER_NAME": "Rhyne Howard", "USG_PCT": 0.27}]
            return []

    monkeypatch.setattr(ls_mod, "get_source",
                        lambda name: _Stats() if name == "wnba_stats_api"
                        else None)
    stats = LeagueStats(WNBA, None)
    env = stats.stat_env(None, [])                 # no ESPN needed at all
    assert stat_opponent_factor(env, "Atlanta Dream", "rebounds") > 1.0
    assert stat_opponent_factor(env, "Seattle Storm", "rebounds") < 1.0
    assert stats.team_base()["atlanta dream"]["fg3m"] == 7.5
    assert stats.player_usage()["rhyne howard"] == 0.27
