"""Injury persistence: the get_team_injuries tool writes the live ESPN feed
through to the persistent player store, reads it back when the feed FAILS (so a
known-out player isn't silently dropped), and clears stale state when the feed
explicitly reports no injuries."""

from engine.ai_orchestrator import AIOrchestrator
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.team_resolver import MLBTeamResolver
from store.market_memory import MarketMemory

_NYY_TEAM_ID = 147


class _ESPN:
    def __init__(self, data):
        self._data = data

    def get_team_injuries(self, espn_id):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


def _tools(espn, repo):
    return MLBResearchTools(MLBTeamResolver(), source_getter={"espn_api": espn}.get,
                            player_repo=repo).tools()


def _call(tools, code="NYY"):
    return AIOrchestrator._execute_niche_tool(
        tools, "get_team_injuries", {"team_short_code": code})


def test_live_injuries_are_persisted():
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN([{"player": "Aaron Judge", "position": "RF",
                       "status": "Day-To-Day", "description": "wrist"}])
        res = _call(_tools(espn, mem.mlb_players))
        assert res["injury_count"] == 1
        assert {r["name_key"] for r in
                mem.mlb_players.team_injuries(_NYY_TEAM_ID)} == {"aaron judge"}
    finally:
        mem.close()


def test_feed_failure_reads_through_persisted():
    mem = MarketMemory(":memory:")
    try:
        mem.mlb_players.set_injury("aaron judge", "IL-10", "wrist",
                                   team_id=_NYY_TEAM_ID, display_name="Aaron Judge")
        res = _call(_tools(_ESPN(RuntimeError("espn down")), mem.mlb_players))
        assert res["from_persisted"] is True
        assert res["live_feed_reason"] == "source_unavailable"
        assert res["injury_count"] == 1
        assert res["injuries"][0]["player"] == "Aaron Judge"
    finally:
        mem.close()


def test_feed_reporting_no_injuries_clears_stale_state():
    mem = MarketMemory(":memory:")
    try:
        mem.mlb_players.set_injury("aaron judge", "IL-10", "wrist",
                                   team_id=_NYY_TEAM_ID, display_name="Aaron Judge")
        res = _call(_tools(_ESPN([]), mem.mlb_players))
        assert res["injury_count"] == 0
        assert res.get("from_persisted") is None       # not a fallback read
        assert mem.mlb_players.team_injuries(_NYY_TEAM_ID) == []
    finally:
        mem.close()


def test_recovered_player_is_cleared_on_fresh_feed():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_players
        # Two players hurt last cycle.
        repo.set_injury("aaron judge", "IL-10", "wrist", team_id=_NYY_TEAM_ID,
                        display_name="Aaron Judge")
        repo.set_injury("gerrit cole", "IL-60", "elbow", team_id=_NYY_TEAM_ID,
                        display_name="Gerrit Cole")
        # Fresh feed lists only Cole → Judge recovered and must drop out.
        espn = _ESPN([{"player": "Gerrit Cole", "position": "SP",
                       "status": "IL-60", "description": "elbow"}])
        _call(_tools(espn, repo))
        assert {r["name_key"] for r in repo.team_injuries(_NYY_TEAM_ID)} == \
            {"gerrit cole"}
    finally:
        mem.close()
