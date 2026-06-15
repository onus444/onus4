"""MLBStatsAPISource: the wrapper returns the documented shapes over a mocked
``statsapi`` library, and the health check reports healthy/unhealthy correctly."""

import pytest

import data_sources.mlb_stats_api as mod
from data_sources.mlb_stats_api import MLBStatsAPISource


class FakeStatsAPI:
    """A stand-in for the MLB-StatsAPI library covering the calls the wrapper
    makes. Shapes mirror the real API's JSON closely enough to exercise parsing."""

    def schedule(self, **params):
        return [{
            "game_id": 777, "game_date": "2026-06-15", "status": "Scheduled",
            "home_name": "New York Mets", "away_name": "Los Angeles Dodgers",
            "home_id": 121, "away_id": 119,
            "home_probable_pitcher": "Home Ace",
            "away_probable_pitcher": "Away Ace",
            "home_probable_pitcher_id": 1001,
            "away_probable_pitcher_id": 1002,
            "venue_name": "Citi Field",
        }]

    def get(self, endpoint, params=None):
        params = params or {}
        if "hydrate" in params:
            group = "hitting" if "hitting" in params["hydrate"] else "pitching"
            stat = ({"runs": 300, "ops": "0.740"} if group == "hitting"
                    else {"runs": 250, "era": "3.80"})
            return {"teams": [{"id": params.get("teamIds"), "stats": [
                {"group": {"displayName": group},
                 "splits": [{"stat": stat}]}]}]}
        return {"teams": [
            {"id": 147, "name": "New York Yankees", "abbreviation": "NYY"},
            {"id": 119, "name": "Los Angeles Dodgers", "abbreviation": "LAD"}]}

    def standings_data(self, season=None):
        return {201: {"teams": [
            {"team_id": 119, "w": 48, "l": 32, "last_ten": "6-4"}]}}

    def lookup_team(self, name):
        return [{"id": 119, "name": "Los Angeles Dodgers", "teamCode": "lan"}]

    def player_stat_data(self, pid, group=None, type=None):
        return {"stats": [{"stats": {
            "era": "3.10", "whip": "1.05", "inningsPitched": "90.0",
            "strikeOuts": 100, "baseOnBalls": 25}}]}


@pytest.fixture
def source(monkeypatch):
    monkeypatch.setattr(mod, "statsapi", FakeStatsAPI())
    return MLBStatsAPISource()


def test_get_schedule_shape(source):
    games = source.get_schedule("2026-06-15")
    assert len(games) == 1
    g = games[0]
    assert g["home_team"] == "New York Mets"
    assert g["away_team"] == "Los Angeles Dodgers"
    assert g["probable_pitcher_home_id"] == 1001
    assert g["record_type"] == "game"


def test_get_team_season_stats_shape(source):
    stats = source.get_team_season_stats(119, season=2026)
    assert stats["runs_scored"] == 300.0
    assert stats["runs_allowed"] == 250.0
    assert stats["wins"] == 48
    assert stats["losses"] == 32
    assert stats["games_played"] == 80
    assert abs(stats["win_pct"] - 0.6) < 1e-9
    assert stats["ops"] == 0.740
    assert stats["era"] == 3.80


def test_get_pitcher_season_stats_shape(source):
    p = source.get_pitcher_season_stats(1001, season=2026)
    assert p["ERA"] == 3.10
    assert p["WHIP"] == 1.05
    assert p["IP"] == 90.0
    assert p["K"] == 100
    assert p["BB"] == 25


def test_get_pitcher_none_when_no_id(source):
    assert source.get_pitcher_season_stats(None) is None


def test_get_all_teams_and_lookup(source):
    teams = source.get_all_teams()
    assert {t["team_id"] for t in teams} == {147, 119}
    assert source.get_team(147)["name"] == "New York Yankees"
    assert source.get_team_by_name("Dodgers")["team_id"] == 119


def test_caching_avoids_repeat_library_calls(source, monkeypatch):
    calls = {"n": 0}
    real_get = source.fetch

    def counting_fetch(query):
        calls["n"] += 1
        return real_get(query)

    monkeypatch.setattr(source, "fetch", counting_fetch)
    source.get_schedule("2026-06-15")
    source.get_schedule("2026-06-15")
    assert calls["n"] == 1   # second call served from cache


# ----------------------------------------------------------- health
def test_health_check_healthy(monkeypatch):
    # Probes a permanent team lookup, not today's schedule — an empty slate
    # (All-Star break) must not degrade the source.
    monkeypatch.setattr(mod, "statsapi", FakeStatsAPI())
    health = MLBStatsAPISource().health_check()
    assert health.healthy is True
    assert "team lookup OK" in health.detail


def test_health_check_healthy_when_no_games_today(monkeypatch):
    # The regression this fix targets: a day with zero scheduled games is a
    # valid in-season state and must stay healthy, because the probe no longer
    # depends on the schedule at all.
    class NoGamesToday(FakeStatsAPI):
        def schedule(self, **params):
            return []
    monkeypatch.setattr(mod, "statsapi", NoGamesToday())
    health = MLBStatsAPISource().health_check()
    assert health.healthy is True


def test_health_check_unhealthy_without_library(monkeypatch):
    monkeypatch.setattr(mod, "statsapi", None)
    src = MLBStatsAPISource()
    health = src.health_check()
    assert health.healthy is False
    assert "not installed" in health.detail
    # And every accessor degrades to empty rather than raising.
    assert src.get_schedule("2026-06-15") == []
    assert src.get_team_season_stats(119)["runs_scored"] is None


def test_health_check_unhealthy_on_api_error(monkeypatch):
    class Broken:
        def lookup_team(self, name):
            raise RuntimeError("network down")
    monkeypatch.setattr(mod, "statsapi", Broken())
    health = MLBStatsAPISource().health_check()
    assert health.healthy is False
    assert "network down" in health.detail


def test_health_check_unhealthy_on_empty_lookup(monkeypatch):
    class EmptyLookup(FakeStatsAPI):
        def lookup_team(self, name):
            return []
    monkeypatch.setattr(mod, "statsapi", EmptyLookup())
    health = MLBStatsAPISource().health_check()
    assert health.healthy is False
    assert "empty" in health.detail
