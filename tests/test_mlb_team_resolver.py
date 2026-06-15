"""MLBTeamResolver: curated alias → team record, live fallback, None on miss."""

from niches.mlb.team_resolver import MLBTeamResolver


def test_resolves_via_curated_map_without_api():
    resolver = MLBTeamResolver(memory=None, mlb_api=None)
    res = resolver.resolve("Bronx Bombers")
    assert res["team_id"] == 147
    assert res["canonical_name"] == "New York Yankees"
    assert res["kalshi_short"] == "NYY"
    assert res["source"] == "curated"


def test_resolves_short_code():
    resolver = MLBTeamResolver()
    assert resolver.resolve("LAD")["team_id"] == 119


def test_unresolvable_returns_none_not_fabricated():
    resolver = MLBTeamResolver()
    assert resolver.resolve("Toronto Raptors") is None
    assert resolver.resolve("") is None


class _FakeAPI:
    def __init__(self):
        self.calls = []

    def get_team_by_name(self, name):
        self.calls.append(name)
        return {"team_id": 999, "name": "Relocated Club", "abbreviation": "RLC"}


def test_live_lookup_fallback_when_curated_misses():
    api = _FakeAPI()
    resolver = MLBTeamResolver(mlb_api=api)
    res = resolver.resolve("Relocated Club")
    assert res["team_id"] == 999
    assert res["source"] == "stats_api"
    assert api.calls == ["Relocated Club"]


def test_curated_map_short_circuits_before_api():
    api = _FakeAPI()
    resolver = MLBTeamResolver(mlb_api=api)
    resolver.resolve("yankees")
    assert api.calls == []   # curated hit never touches the API
