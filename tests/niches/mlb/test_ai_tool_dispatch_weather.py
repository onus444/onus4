"""The AI's get_weather_for_game tool routes through the open_meteo source.

Exercises the FULL generic path: the MLB niche registers the tool via
``research_tools()``, and the orchestrator's niche-agnostic dispatcher
(``_execute_niche_tool``) routes the call by name to the handler, which fetches
from open_meteo.
"""

from engine.ai_orchestrator import AIOrchestrator
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.team_resolver import MLBTeamResolver


class _FakeOpenMeteo:
    def __init__(self):
        self.calls = []

    def get_game_time_weather(self, lat, lng, when):
        self.calls.append((lat, lng, when))
        return {"temperature_f": 68.0, "wind_speed_mph": 12.0,
                "wind_direction_deg": 180, "precipitation_probability": 0.10,
                "weather_description": "Mainly clear", "observed_at": "x"}


def _tools(sources):
    return MLBResearchTools(MLBTeamResolver(),
                            source_getter=sources.get).tools()


def test_weather_tool_registered_and_routes_to_open_meteo():
    weather = _FakeOpenMeteo()
    tools = _tools({"open_meteo": weather})
    assert "get_weather_for_game" in tools

    result = AIOrchestrator._execute_niche_tool(
        tools, "get_weather_for_game",
        {"team_short_code": "NYY", "game_datetime_utc": "2026-06-15T23:05:00Z"})

    assert weather.calls, "open_meteo was not consulted"
    lat, lng, _ = weather.calls[0]
    assert round(lat, 2) == 40.83 and round(lng, 2) == -73.93   # Yankee Stadium
    assert result["temperature_f"] == 68.0
    assert result["wind_blowing_out"] is True


def test_dome_team_short_circuits_without_calling_source():
    weather = _FakeOpenMeteo()
    tools = _tools({"open_meteo": weather})
    result = AIOrchestrator._execute_niche_tool(
        tools, "get_weather_for_game",
        {"team_short_code": "TOR", "game_datetime_utc": "2026-06-15T23:05:00Z"})
    assert result["is_dome"] is True
    assert weather.calls == []


def test_missing_source_degrades_to_canonical_empty():
    tools = _tools({})    # open_meteo not registered
    result = AIOrchestrator._execute_niche_tool(
        tools, "get_weather_for_game",
        {"team_short_code": "NYY", "game_datetime_utc": "2026-06-15T23:05:00Z"})
    # Canonical contract (Sprint 15): structured empty, not an ad-hoc error key.
    assert result["is_empty"] is True
    assert result["empty_reason"] in ("disabled", "source_unavailable",
                                      "source_returned_empty")
    assert result["source"] == "open_meteo"
