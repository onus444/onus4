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
