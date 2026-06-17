"""The AI's get_team_splits tool routes through the pybaseball source."""

from engine.ai_orchestrator import AIOrchestrator
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.team_resolver import MLBTeamResolver


class _FakePyb:
    def __init__(self):
        self.calls = []

    def get_team_splits(self, team_abbr, split_type, season=None):
        self.calls.append((team_abbr, split_type))
        return {"available": True, "OPS": 0.745, "wOBA": 0.322}


def _tools(sources):
    return MLBResearchTools(MLBTeamResolver(),
                            source_getter=sources.get).tools()


def test_splits_tool_routes_to_pybaseball():
    pyb = _FakePyb()
    tools = _tools({"pybaseball_source": pyb})
    assert "get_team_splits" in tools

    result = AIOrchestrator._execute_niche_tool(
        tools, "get_team_splits",
        {"team_short_code": "LAD", "split_type": "platoon"})

    assert pyb.calls == [("LAD", "platoon")]
    assert result["split_type"] == "platoon"
    assert result["available"] is True
    assert result["OPS"] == 0.745
    assert result["team"] == "Los Angeles Dodgers"


def test_pitcher_advanced_tool_routes_to_pybaseball():
    class _PybPitcher:
        def __init__(self):
            self.calls = []

        def get_pitcher_advanced(self, name, season=None):
            self.calls.append(name)
            return {"player_name": name, "FIP": 2.71, "ERA": 3.42}

    pyb = _PybPitcher()
    tools = _tools({"pybaseball_source": pyb})
    result = AIOrchestrator._execute_niche_tool(
        tools, "get_pitcher_advanced_stats", {"player_name": "Blake Snell"})
    assert pyb.calls == ["Blake Snell"]
    assert result["FIP"] == 2.71


def test_missing_source_degrades_to_canonical_empty():
    tools = _tools({})
    result = AIOrchestrator._execute_niche_tool(
        tools, "get_team_splits",
        {"team_short_code": "LAD", "split_type": "platoon"})
    assert result["is_empty"] is True
    assert result["source"] == "pybaseball_source"
