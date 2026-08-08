"""Sport-parameterized Odds API instances: the WNBA instance hits basketball
URLs under its own name, shares ONE monthly budget with the MLB instance, and
its player_* prop markets survive the event-odds parser."""

import types

from data_sources.the_odds_api import TheOddsAPISource


def _cfg(**over):
    base = {"the_odds_api_base": "https://example.test/v4",
            "the_odds_api_key": "KEY", "the_odds_api_regions": "us",
            "the_odds_api_markets": ["h2h", "totals"],
            "the_odds_api_monthly_credit_budget": 480,
            "the_odds_api_cache_seconds": 3600,
            "the_odds_api_event_odds_enabled": True}
    base.update(over)
    return types.SimpleNamespace(**base)


def _wnba(cfg=None, memory=None):
    return TheOddsAPISource(
        cfg or _cfg(), memory=memory,
        sport_key="basketball_wnba", name="the_odds_api_wnba",
        default_prop_markets=["player_points", "player_threes"])


class _Resp:
    status_code = 200
    headers = {"x-requests-last": "2", "x-requests-remaining": "400"}

    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def test_wnba_instance_identity_and_urls(monkeypatch):
    src = _wnba()
    assert src.name == "the_odds_api_wnba"
    assert src.sport_key == "basketball_wnba"
    seen = {}

    def fake_get(url, params=None, timeout=None):
        seen["url"] = url
        return _Resp([])

    monkeypatch.setattr(src._session, "get", fake_get)
    src.fetch({"kind": "odds"})
    assert "/sports/basketball_wnba/odds" in seen["url"]
    src.fetch({"kind": "event_odds", "event_id": "E1"})
    assert "/sports/basketball_wnba/events/E1/odds" in seen["url"]
    src.fetch({"kind": "historical_events", "date": "2026-07-13T00:00:00Z"})
    assert "/historical/sports/basketball_wnba/events" in seen["url"]


def test_default_instance_is_unchanged_mlb():
    src = TheOddsAPISource(_cfg())
    assert src.name == "the_odds_api"
    assert src.sport_key == "baseball_mlb"
    assert src.player_prop_markets == ["batter_home_runs"]


def test_instances_share_one_budget_bucket():
    """The provider meters per API KEY, not per sport, so both instances must
    draw from the same tracked allowances — spend on one is visible to the
    other. That still holds now that there are TWO keys: each has its own
    meter, and both meters are shared across every sport instance."""
    from store.market_memory import MarketMemory
    mem = MarketMemory(":memory:")
    try:
        mlb = TheOddsAPISource(_cfg(), memory=mem)
        wnba = _wnba(memory=mem)
        meters = [s["meter"] for s in mlb.pool.snapshot()]
        assert meters == [s["meter"] for s in wnba.pool.snapshot()]
        assert "the_odds_api" in meters

        # Spend on the MLB instance; the WNBA instance sees it gone. The
        # sharing is through the durable counter, which is why this needs a
        # real store — two instances with no memory keep separate tallies.
        before = wnba.pool.remaining()
        mlb.pool.record(mlb.pool.select(1), 3)
        assert wnba.pool.remaining() == before - 3
    finally:
        mem.close()


def test_basketball_player_props_survive_the_parser():
    src = _wnba()
    event = {"id": "E1", "bookmakers": [{"key": "book1", "markets": [{
        "key": "player_points",
        "outcomes": [
            {"name": "Over", "description": "Nneka Ogwumike",
             "price": 1.87, "point": 11.5},
            {"name": "Under", "description": "Nneka Ogwumike",
             "price": 1.95, "point": 11.5},
        ]}]}]}
    records = src.normalize({"backend": "api", "kind": "event_odds",
                             "data": event})
    assert len(records) == 1
    rec = records[0]
    assert rec["market_key"] == "player_points"
    assert rec["player"] == "Nneka Ogwumike"
    assert rec["point"] == 11.5
    assert 0.4 < rec["prob"] < 0.6              # de-vigged two-way
    assert rec["pos_dec"] == 1.87 and rec["neg_dec"] == 1.95
