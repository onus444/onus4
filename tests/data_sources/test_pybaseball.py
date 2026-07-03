"""PyBaseball source: dict (not DataFrame) returns, caching, lazy-import safety.

pybaseball is NOT installed in CI, so the missing-library path is exercised for
real (health degrades, accessors return empty). The DataFrame→dict conversion
and caching are exercised by injecting a fake pybaseball module.
"""

import types

from data_sources.pybaseball_source import (PyBaseballSource, _find_name_row,
                                             _norm_name)


class _FakeDF:
    """Minimal DataFrame stand-in exposing the one method the source uses."""

    def __init__(self, records):
        self._records = records

    def to_dict(self, orient="records"):
        assert orient == "records"
        return list(self._records)


class _FakePyb:
    def __init__(self, counter):
        self._counter = counter

    def pitching_stats(self, *args, **kwargs):
        return _FakeDF([
            {"Name": "Blake Snell", "FIP": 2.71, "ERA": 3.42,
             "xFIP": 2.90, "SIERA": 2.85, "K%": "30.0%", "BB%": "8.0%",
             "IP": 95.0},
        ])

    def team_pitching(self, *args, **kwargs):
        return _FakeDF([{"Team": "NYY", "FIP": 3.50, "ERA": 3.60,
                         "WHIP": 1.15, "K%": "24.0%", "BB%": "7.0%"}])

    def team_batting(self, *args, **kwargs):
        return _FakeDF([{"Team": "NYY", "OPS": 0.780, "wOBA": 0.330,
                         "wRC+": 112}])

    def park_factors(self, season):
        self._counter["park"] += 1
        return _FakeDF([{"Team": "COL", "Runs": 115},
                        {"Team": "SD", "Runs": 92}])


def _source(tmp_path, fake):
    cfg = types.SimpleNamespace(pybaseball_cache_dir=str(tmp_path / "pyb"))
    src = PyBaseballSource(config=cfg)
    src._pyb = lambda: fake  # type: ignore[assignment]
    return src


# --------------------------------------------------- lazy import / degrade
def test_missing_library_health_is_unhealthy():
    # No fake injected: the real lazy import runs; pybaseball isn't installed.
    src = PyBaseballSource(config=None)
    if src.available:                      # installed in some envs — skip then
        return
    health = src.health_check()            # must not raise
    assert not health.healthy
    assert "pybaseball" in health.detail


def test_missing_library_accessors_return_empty():
    src = PyBaseballSource(config=None)
    if src.available:
        return
    assert src.get_park_factors() == {}
    assert src.get_team_pitching_stats("NYY") == {}
    assert src.get_pitcher_advanced("Blake Snell") is None


# --------------------------------------------------- dict (not DataFrame) returns
def test_pitcher_advanced_returns_dict(tmp_path):
    counter = {"park": 0}
    src = _source(tmp_path, _FakePyb(counter))
    stats = src.get_pitcher_advanced("Blake Snell")
    assert isinstance(stats, dict)
    assert stats["FIP"] == 2.71
    assert stats["ERA"] == 3.42
    assert stats["K_pct"] == 0.30        # '30.0%' → 0.30 fraction


def test_team_pitching_returns_dict(tmp_path):
    src = _source(tmp_path, _FakePyb({"park": 0}))
    stats = src.get_team_pitching_stats("NYY")
    assert isinstance(stats, dict)
    assert stats["FIP"] == 3.50
    assert stats["BB_pct"] == 0.07


def test_park_factors_returns_plain_dict(tmp_path):
    src = _source(tmp_path, _FakePyb({"park": 0}))
    factors = src.get_park_factors(2026)
    assert isinstance(factors, dict)
    assert factors["COL"] == 115.0
    assert factors["SD"] == 92.0


# --------------------------------------------------- sprint speed (Savant)
class _FakePybSprint:
    def __init__(self, counter):
        self._counter = counter

    def statcast_sprint_speed(self, season, min_opp=10):
        self._counter["sprint"] += 1
        return _FakeDF([
            {"last_name, first_name": "Witt Jr., Bobby",
             "sprint_speed": 30.4, "hp_to_1b": 4.11},
            {"last_name, first_name": "Molina, Slow",
             "sprint_speed": 24.9, "hp_to_1b": 4.9},
        ])


def test_sprint_speed_resolves_and_shares_the_board(tmp_path):
    counter = {"sprint": 0}
    src = _source(tmp_path, _FakePybSprint(counter))
    out = src.get_sprint_speed("Bobby Witt Jr.", season=2026)
    assert out["sprint_speed_fps"] == 30.4
    assert out["hp_to_1b"] == 4.11
    # Second player reads the SAME shared leaderboard — one fetch total.
    assert src.get_sprint_speed("Slow Molina",
                                season=2026)["sprint_speed_fps"] == 24.9
    assert counter["sprint"] == 1
    # Unknown runner (not on the board) degrades to empty.
    assert src.get_sprint_speed("Nobody Fast", season=2026) == {}
    assert src.get_sprint_speed("", season=2026) == {}


# --------------------------------------------------- caching
def test_caching_avoids_repeat_library_calls(tmp_path):
    counter = {"park": 0}
    src = _source(tmp_path, _FakePyb(counter))
    src.get_park_factors(2026)
    src.get_park_factors(2026)
    assert counter["park"] == 1          # second read served from memo/disk


def test_disk_cache_survives_new_instance(tmp_path):
    counter = {"park": 0}
    fake = _FakePyb(counter)
    src1 = _source(tmp_path, fake)
    src1.get_park_factors(2026)
    # A fresh instance pointed at the same cache dir reads from disk, not pyb.
    src2 = _source(tmp_path, fake)
    src2.get_park_factors(2026)
    assert counter["park"] == 1


# ----------------------------------------- Baseball Savant statcast + breaker
class _SavantPyb:
    """Fakes the Savant leaderboard functions, counting fetches so we can prove
    each season board is fetched ONCE and shared across players."""

    def __init__(self, counter, fail=False):
        self._counter = counter
        self._fail = fail

    def statcast_batter_expected_stats(self, season):
        self._counter["xbat"] += 1
        if self._fail:
            raise RuntimeError("Received status code 403")
        return _FakeDF([{"last_name, first_name": "Judge, Aaron",
                         "est_ba": 0.300, "est_slg": 0.620, "est_woba": 0.420},
                        {"last_name, first_name": "Betts, Mookie",
                         "est_ba": 0.280, "est_slg": 0.500, "est_woba": 0.360}])

    def statcast_batter_exitvelo_barrels(self, season):
        self._counter["barrels"] += 1
        if self._fail:
            raise RuntimeError("Received status code 403")
        return _FakeDF([{"last_name, first_name": "Judge, Aaron",
                         "brl_percent": 18.5, "ev95percent": 55.0,
                         "avg_hit_speed": 95.0}])

    def statcast_pitcher_expected_stats(self, season):
        self._counter["xpit"] += 1
        return _FakeDF([{"last_name, first_name": "Skenes, Paul",
                         "est_woba": 0.270, "est_ba": 0.205, "est_slg": 0.330}])


def test_savant_passes_low_minpa_to_widen_the_board():
    # A version that ACCEPTS minPA gets it (so part-time hitters are included).
    seen = {}

    class _Pyb:
        def statcast_batter_expected_stats(self, season, minPA=None):
            seen["minPA"] = minPA
            return _FakeDF([{"last_name, first_name": "Judge, Aaron",
                             "est_ba": 0.3, "est_slg": 0.6, "est_woba": 0.4}])

        def statcast_batter_exitvelo_barrels(self, season, minBBE=None):
            seen["minBBE"] = minBBE
            return _FakeDF([])

    import types as _t
    src = PyBaseballSource(config=_t.SimpleNamespace(pybaseball_cache_dir="/tmp/x"))
    src._pyb = lambda: _Pyb()
    src._cache_path = lambda key: "/nonexistent/never"   # force a live fetch
    prof = src.get_batter_statcast_profile("Aaron Judge")
    assert seen["minPA"] == 1 and seen["minBBE"] == 1
    assert prof["xba"] == 0.3


def test_savant_falls_back_when_kwarg_unsupported(tmp_path):
    # A version that does NOT accept minPA still works (falls back to fn(season)).
    class _OldPyb:
        def statcast_batter_expected_stats(self, season):
            return _FakeDF([{"last_name, first_name": "Judge, Aaron",
                             "est_ba": 0.28, "est_slg": 0.55, "est_woba": 0.38}])

        def statcast_batter_exitvelo_barrels(self, season):
            return _FakeDF([])

    src = _source(tmp_path, _OldPyb())
    prof = src.get_batter_statcast_profile("Aaron Judge")
    assert prof["xslg"] == 0.55          # data still flows via the fallback


def test_batter_statcast_profile_from_savant(tmp_path):
    src = _source(tmp_path, _SavantPyb({"xbat": 0, "barrels": 0}))
    prof = src.get_batter_statcast_profile("Aaron Judge")
    assert prof["xba"] == 0.300 and prof["xslg"] == 0.620
    assert prof["xwoba"] == 0.420
    assert prof["barrel_pct"] == 0.185          # 18.5% → 0.185 fraction
    assert round(prof["iso"], 3) == 0.320        # xSLG − xBA


def test_savant_leaderboard_fetched_once_across_players(tmp_path):
    counter = {"xbat": 0, "barrels": 0}
    src = _source(tmp_path, _SavantPyb(counter))
    src.get_batter_statcast_profile("Aaron Judge")
    src.get_batter_statcast_profile("Mookie Betts")
    src.get_batter_statcast_profile("Aaron Judge")
    # One leaderboard fetch each, shared across every player — not per-player.
    assert counter["xbat"] == 1
    assert counter["barrels"] == 1


def test_blocked_leaderboard_circuit_breaks(tmp_path):
    counter = {"xbat": 0, "barrels": 0}
    src = _source(tmp_path, _SavantPyb(counter, fail=True))
    assert src.get_batter_statcast_profile("Aaron Judge") == {}
    assert src.get_batter_statcast_profile("Mookie Betts") == {}
    assert src.get_batter_statcast_profile("Someone Else") == {}
    # The blocked board is hit ONCE, then negative-cached — no per-player storm.
    assert counter["xbat"] == 1
    season = src._current_season()
    assert src.leaderboard_ok(f"statcast_batter_expected_stats:{season}") is False


# --------------------------------------------------- tolerant name matching
def test_norm_name_folds_accents_punct_and_suffixes():
    assert _norm_name("José Ramírez") == "jose ramirez"
    assert _norm_name("Ronald Acuña Jr.") == "ronald acuna"
    assert _norm_name("Vladimir Guerrero II") == "vladimir guerrero"
    # Punctuation becomes a space; what matters is BOTH sides fold identically.
    assert _norm_name("Shea O'Neil") == "shea o neil"
    assert _norm_name("Shea O'Neil") == _norm_name("Shea O Neil")


def test_find_name_row_matches_through_accents_and_suffix():
    records = [{"Name": "José Ramírez", "FIP": 3.0},
               {"Name": "Ronald Acuña Jr.", "FIP": 4.0}]
    assert _find_name_row(records, "Jose Ramirez")["FIP"] == 3.0
    assert _find_name_row(records, "Ronald Acuna")["FIP"] == 4.0


def test_find_name_row_initial_last_match_when_unique():
    records = [{"Name": "Freddy Peralta", "FIP": 3.1},
               {"Name": "Corbin Burnes", "FIP": 2.9}]
    # 'F. Peralta' → unique first-initial+last match.
    assert _find_name_row(records, "F. Peralta")["FIP"] == 3.1


def test_find_name_row_initial_last_ambiguous_is_skipped():
    records = [{"Name": "Jon Gray", "FIP": 4.0},
               {"Name": "Josiah Gray", "FIP": 4.5}]
    # Two 'J. Gray' → ambiguous, refuse rather than match the wrong pitcher.
    assert _find_name_row(records, "J. Gray") == {}


class _AccentPyb:
    def pitching_stats(self, *args, **kwargs):
        return _FakeDF([{"Name": "José Berríos", "FIP": 3.55, "ERA": 3.80,
                         "K%": "24.0%", "BB%": "6.0%", "IP": 100.0}])


def test_pitcher_advanced_resolves_accented_name(tmp_path):
    src = _source(tmp_path, _AccentPyb())
    stats = src.get_pitcher_advanced("Jose Berrios")
    assert stats is not None
    assert stats["FIP"] == 3.55


class _WarmPyb:
    """Fakes the four shared Savant leaderboards warm_leaderboards prefetches."""

    def _board(self, season, **kwargs):
        return _FakeDF([{"last_name, first_name": "A, B", "est_ba": 0.3,
                         "sprint_speed": 28.0}])

    statcast_batter_expected_stats = _board
    statcast_batter_exitvelo_barrels = _board
    statcast_pitcher_expected_stats = _board
    statcast_sprint_speed = _board


def test_warm_leaderboards_prefetches_the_shared_boards(tmp_path):
    src = _source(tmp_path, _WarmPyb())
    loaded = src.warm_leaderboards(season=2026)
    assert set(loaded) == {"statcast_batter_expected_stats",
                           "statcast_batter_exitvelo_barrels",
                           "statcast_pitcher_expected_stats",
                           "statcast_sprint_speed"}
    assert all(v == 1 for v in loaded.values())


def test_warm_leaderboards_degrades_without_library():
    cold = PyBaseballSource(config=None)
    if cold.available:
        return
    # No library → every board is 0, never raises.
    assert all(v == 0 for v in cold.warm_leaderboards(2026).values())
