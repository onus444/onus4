"""The AI's get_team_injuries tool routes through the espn_api source, mapping
the team's Kalshi short code to its ESPN team id."""

from engine.ai_orchestrator import AIOrchestrator
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.team_resolver import MLBTeamResolver


class _FakeESPN:
    def __init__(self):
        self.calls = []

    def get_team_injuries(self, espn_id):
        self.calls.append(espn_id)
        return [
            {"player": "Aaron Judge", "position": "RF", "status": "Day-To-Day",
             "description": "Wrist soreness"},
            {"player": "Gerrit Cole", "position": "SP", "status": "IL-60",
             "description": "Elbow"},
        ]


def _tools(sources):
    return MLBResearchTools(MLBTeamResolver(),
                            source_getter=sources.get).tools()


def test_injuries_tool_routes_to_espn_with_mapped_id():
    espn = _FakeESPN()
    tools = _tools({"espn_api": espn})
    assert "get_team_injuries" in tools

    result = AIOrchestrator._execute_niche_tool(
        tools, "get_team_injuries", {"team_short_code": "NYY"})

    # NYY → ESPN team id 10 (its Stats-API id is 147 — the mapping is the point).
    assert espn.calls == [10]
    assert result["injury_count"] == 2
    assert result["injuries"][0]["player"] == "Aaron Judge"
    assert result["injuries"][1]["status"] == "IL-60"


def test_unresolved_team_returns_canonical_empty():
    tools = _tools({"espn_api": _FakeESPN()})
    result = AIOrchestrator._execute_niche_tool(
        tools, "get_team_injuries", {"team_short_code": "ZZZ"})
    assert result["is_empty"] is True
    assert result["empty_reason"] == "entity_not_found"


def test_missing_espn_source_degrades_to_canonical_empty():
    tools = _tools({})
    result = AIOrchestrator._execute_niche_tool(
        tools, "get_team_injuries", {"team_short_code": "NYY"})
    assert result["is_empty"] is True
    assert result["source"] == "espn_api"
