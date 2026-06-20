"""Persisting resolved game association back onto market metadata (#prior-fix)."""

from discovery.market_discovery import DiscoveredMarket
from store.market_memory import MarketMemory


def _market(mid="KXMLBHR-1"):
    return DiscoveredMarket(
        market_id=mid, event_ticker="E", series_ticker="KXMLBHR",
        title="Judge HR", niche="mlb", closes_at="", yes_bid=40, yes_ask=44,
        volume=10, category="", metadata={"market_type": "player_home_run",
                                          "subject_player": "Aaron Judge"})


def test_merge_adds_resolution_facts():
    mem = MarketMemory(":memory:")
    try:
        mem.upsert_market(_market())
        mem.merge_market_metadata("KXMLBHR-1", {
            "matched_game_pk": 777, "home_team_id": 147, "away_team_id": 121})
        meta = mem.get_market("KXMLBHR-1")["metadata"]
        assert meta["matched_game_pk"] == 777
        assert meta["home_team_id"] == 147
        # Existing keys preserved.
        assert meta["subject_player"] == "Aaron Judge"
    finally:
        mem.close()


def test_merge_skips_none_values():
    mem = MarketMemory(":memory:")
    try:
        mem.upsert_market(_market())
        mem.merge_market_metadata("KXMLBHR-1", {"matched_game_pk": 777})
        mem.merge_market_metadata("KXMLBHR-1", {"matched_game_pk": None,
                                                "home_team_id": 5})
        meta = mem.get_market("KXMLBHR-1")["metadata"]
        # A later None never erases a previously-resolved fact.
        assert meta["matched_game_pk"] == 777
        assert meta["home_team_id"] == 5
    finally:
        mem.close()


def test_merge_noop_for_unknown_market():
    mem = MarketMemory(":memory:")
    try:
        mem.merge_market_metadata("NOPE", {"matched_game_pk": 1})  # no raise
        assert mem.get_market("NOPE") is None
    finally:
        mem.close()
