"""Thesis-only housekeeping: leftover followed Kalshi markets are unfollowed when
the trading pipeline is off, and left alone when it's on."""

import types

from discovery.market_discovery import DiscoveredMarket
from niches.mlb.niche import MLBNiche
from store.market_memory import MarketMemory


def _dm(mid):
    return DiscoveredMarket(
        market_id=mid, event_ticker="KXMLBHRR-EVT", series_ticker="KXMLBHRR",
        title="leftover", niche="mlb", closes_at="2026-06-22T22:00:00Z",
        yes_bid=0.5, yes_ask=0.5, volume=0, category="MLB",
        metadata={"market_type": "player_hits_runs_rbis"})


def _niche(mem, *, kalshi):
    n = MLBNiche(config=types.SimpleNamespace(kalshi_pipeline_enabled=kalshi))
    n.memory = mem
    return n


def _follow(mem, mid):
    mem.upsert_market(_dm(mid))
    mem.mark_following(mid, "mlb", "legacy follow")


def test_unfollows_leftovers_when_kalshi_off():
    mem = MarketMemory(":memory:")
    try:
        _follow(mem, "KXMLBHRR-1")
        _follow(mem, "KXMLBHRR-2")
        assert len(mem.get_followed_markets("mlb")) == 2
        res = _niche(mem, kalshi=False).bootstrap_unfollow_kalshi_in_thesis_mode()
        assert res["status"] == "complete"
        assert mem.get_followed_markets("mlb") == []
    finally:
        mem.close()


def test_noop_when_kalshi_on():
    mem = MarketMemory(":memory:")
    try:
        _follow(mem, "KXMLBHRR-1")
        res = _niche(mem, kalshi=True).bootstrap_unfollow_kalshi_in_thesis_mode()
        assert res["status"] == "already_complete"
        assert len(mem.get_followed_markets("mlb")) == 1   # untouched
    finally:
        mem.close()


def test_idempotent_when_nothing_followed():
    mem = MarketMemory(":memory:")
    try:
        res = _niche(mem, kalshi=False).bootstrap_unfollow_kalshi_in_thesis_mode()
        assert res["status"] == "already_complete"
    finally:
        mem.close()
