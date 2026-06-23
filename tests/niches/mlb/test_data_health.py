"""Per-game data-source health: truthful in/blocked/unknown, never false-green."""

import types

from niches.mlb.data_health import game_data_health


def _src(statcast):
    return types.SimpleNamespace(statcast_ok=lambda: statcast)


def test_all_in_when_statcast_and_park_present():
    entry = {"preview": {"park_factor": 1.05}, "theses": [{"player": "x"}]}
    health = game_data_health(entry, {"pybaseball_source": _src(True),
                                      "mlb_prop_consensus": object()})
    assert health["all_ok"] is True
    assert health["summary"] == "✓ all data sources in"


def test_flags_blocked_statcast():
    entry = {"preview": {"park_factor": 1.0}, "theses": [{"player": "x"}]}
    health = game_data_health(entry, {"pybaseball_source": _src(False),
                                      "mlb_prop_consensus": object()})
    assert health["all_ok"] is False
    assert health["blocked"] == ["Statcast (Savant)"]
    assert "blocked: Statcast (Savant)" in health["summary"]


def test_unknown_is_not_blocked():
    # Statcast not consulted (None) and no consensus wired → unknown, not blocked.
    entry = {"preview": {}, "theses": []}
    health = game_data_health(entry, {"pybaseball_source": _src(None)})
    assert health["all_ok"] is True            # nothing is BLOCKED
    assert "unconfirmed" in health["summary"]
    # Each source is reported, none falsely green.
    assert {r["source"] for r in health["rows"]} == {
        "MLB Stats API", "Statcast (Savant)", "Park factor",
        "Market lines (Odds API)"}
