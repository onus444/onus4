"""ESPN source: scoreboard parsing, injury-list parsing, graceful degrade.

Offline — ``_get_json`` is stubbed with representative (illustrative) ESPN
payloads. The parsers are deliberately defensive; these tests pin the shapes the
MLB niche relies on while a schema drift is expected to degrade to [] not crash.
"""

from data_sources.espn_api import ESPNSource

_SCOREBOARD = {
    "events": [{
        "id": "401580000",
        "date": "2026-06-15T23:05Z",
        "status": {"type": {"name": "STATUS_SCHEDULED"}},
        "competitions": [{
            "competitors": [
                {"homeAway": "home", "score": "0",
                 "team": {"id": "10", "displayName": "New York Yankees"}},
                {"homeAway": "away", "score": "0",
                 "team": {"id": "4", "displayName": "Chicago White Sox"}},
            ],
        }],
    }],
}

_INJURIES = {
    "injuries": [
        {"athlete": {"displayName": "Aaron Judge",
                     "position": {"abbreviation": "RF"}},
         "status": "Day-To-Day", "longComment": "Wrist soreness",
         "date": "2026-06-14T12:00Z"},
        {"athlete": {"displayName": "Gerrit Cole",
                     "position": {"abbreviation": "SP"}},
         "status": "IL-60", "longComment": "Elbow surgery recovery"},
    ],
}


def _source(payload):
    src = ESPNSource(config=None)
    captured = {}

    def fake_get_json(url, params=None, headers=None, timeout=15.0):
        captured["url"] = url
        captured["params"] = params
        return payload

    src._get_json = fake_get_json  # type: ignore[assignment]
    return src, captured


def test_scoreboard_parsed():
    src, captured = _source(_SCOREBOARD)
    games = src.get_scoreboard("2026-06-15")
    assert "scoreboard" in captured["url"]
    assert captured["params"]["dates"] == "20260615"   # dashes stripped
    assert len(games) == 1
    g = games[0]
    assert g["home_team"] == "New York Yankees"
    assert g["away_team"] == "Chicago White Sox"
    assert g["home_team_id"] == "10"
    assert g["status"] == "STATUS_SCHEDULED"


def test_injuries_parsed_with_status_and_description():
    src, captured = _source(_INJURIES)
    injuries = src.get_team_injuries(10)
    assert "teams/10/injuries" in captured["url"]
    assert len(injuries) == 2
    judge = injuries[0]
    assert judge["player"] == "Aaron Judge"
    assert judge["position"] == "RF"
    assert judge["status"] == "Day-To-Day"
    assert "Wrist" in judge["description"]
    assert injuries[1]["status"] == "IL-60"


def test_injuries_empty_team_id_returns_empty():
    src, _ = _source(_INJURIES)
    assert src.get_team_injuries(None) == []


def test_injury_cache_ttl_is_shorter_than_default():
    src = ESPNSource(config=None)
    assert src.cache_ttl_for({"kind": "injuries"}) <= \
        src.cache_ttl_for({"kind": "scoreboard"})


def test_schema_drift_degrades_to_empty_not_crash():
    # A wildly different payload must parse to [] rather than raising.
    src, _ = _source({"totally": "different"})
    assert src.get_scoreboard() == []
    assert src.get_team_injuries(10) == []


def test_health_check_degrades_not_raises():
    src = ESPNSource(config=None)

    def boom(*a, **k):
        raise RuntimeError("403 Forbidden")

    src._get_json = boom  # type: ignore[assignment]
    health = src.health_check()   # must not raise
    assert not health.healthy
    assert "403" in health.detail
