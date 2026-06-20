"""MLB discovery is player-props only: legacy game/series/totals series are
declined and denied, and player-prop market shapes classify by learned metadata.
"""

import types

from niches.base import MarketType
from niches.mlb.discovery import MLBDiscovery


def _classify(disc, series, ticker="T", metadata=None):
    market = types.SimpleNamespace(market_id=ticker, metadata=metadata or {})
    return disc.classify_market_type(series, market)


def test_legacy_game_market_types_declined():
    disc = MLBDiscovery()
    # The niche no longer bets who wins a game/series/total — those decline.
    assert _classify(disc, "KXMLBGAME") == MarketType.DECLINED
    assert _classify(disc, "KXMLBSERIES") == MarketType.DECLINED
    assert _classify(disc, "KXMLBTOTALRUNS") == MarketType.DECLINED
    assert _classify(disc, "KXMLBWORLDSERIES") == MarketType.DECLINED
    assert _classify(disc, "KXNFLGAME") == MarketType.DECLINED


def test_player_prop_market_shapes():
    disc = MLBDiscovery()
    hr = _classify(disc, "KXMLBHR", metadata={"market_type": "player_home_run"})
    hits = _classify(disc, "KXMLBHITS", metadata={"market_type": "player_hits"})
    ks = _classify(disc, "KXMLBSO",
                   metadata={"market_type": "player_strikeouts"})
    assert hr == MarketType.YES_NO_EVENT
    assert hits == MarketType.OVER_UNDER
    assert ks == MarketType.OVER_UNDER


def test_legacy_game_series_is_denied():
    disc = MLBDiscovery()
    verdict, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXMLBGAME", "title": "MLB game winner"})
    assert verdict == "no_match"
    assert method == "denylist"


def test_no_prefix_fallback_claims():
    """Player-prop series prefixes aren't known up front, so the prefix-based
    fallback scan claims nothing — discovery relies on the LLM series matcher."""
    disc = MLBDiscovery()
    markets = [
        {"ticker": "KXMLBGAME-26JUN15LADNYM-LAD", "series_ticker": "KXMLBGAME"},
        {"ticker": "KXNBAGAME-1", "series_ticker": "KXNBAGAME"},
    ]
    assert disc.claim_markets(markets) == []
