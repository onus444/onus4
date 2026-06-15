"""MLB discovery: KXMLB* tickers classified into the right MarketType, metadata
extracted from the ticker."""

import types

from niches.base import MarketType
from niches.mlb.discovery import MLBDiscovery


def _classify(disc, series, ticker="T"):
    market = types.SimpleNamespace(market_id=ticker)
    return disc.classify_market_type(series, market)


def test_classify_market_types():
    disc = MLBDiscovery()
    assert _classify(disc, "KXMLBGAME") == MarketType.HEAD_TO_HEAD
    assert _classify(disc, "KXMLBSERIES") == MarketType.HEAD_TO_HEAD
    assert _classify(disc, "KXMLBPLAYOFF") == MarketType.HEAD_TO_HEAD
    assert _classify(disc, "KXMLBTOTALRUNS") == MarketType.OVER_UNDER
    assert _classify(disc, "KXMLBWORLDSERIES") == MarketType.LARGE_FIELD_WINNER
    assert _classify(disc, "KXNFLGAME") == MarketType.DECLINED


def test_extract_metadata_from_ticker():
    disc = MLBDiscovery()
    meta = disc.extract_metadata({"ticker": "KXMLBGAME-26JUN15LADNYM-LAD"})
    assert meta["market_type"] == "match_winner"
    assert meta["subject_team"] == "LAD"
    assert meta["game"] == "MLB"


def test_claim_series_markets():
    disc = MLBDiscovery()
    markets = [
        {"ticker": "KXMLBGAME-26JUN15LADNYM-LAD", "series_ticker": "KXMLBGAME",
         "event_ticker": "E", "title": "Dodgers beat Mets?",
         "yes_bid": 0.55, "yes_ask": 0.57, "volume": 100,
         "close_time": "2026-06-15T22:00:00Z"},
        {"ticker": "KXMLBTOTALRUNS-26JUN15LADNYM-8.5",
         "series_ticker": "KXMLBTOTALRUNS", "event_ticker": "E",
         "title": "Over 8.5 runs?", "yes_bid": 0.5, "yes_ask": 0.52,
         "volume": 50, "close_time": "2026-06-15T22:00:00Z"},
    ]
    claimed = disc.claim_series_markets(markets)
    assert len(claimed) == 2
    assert all(c.niche == "mlb" for c in claimed)
    by_id = {c.market_id: c for c in claimed}
    assert by_id["KXMLBTOTALRUNS-26JUN15LADNYM-8.5"].metadata["threshold"] == 8.5


def test_claim_markets_fallback_scan():
    disc = MLBDiscovery()
    markets = [
        {"ticker": "KXMLBGAME-26JUN15LADNYM-LAD", "series_ticker": "KXMLBGAME"},
        {"ticker": "KXNBAGAME-1", "series_ticker": "KXNBAGAME"},
    ]
    claimed = disc.claim_markets(markets)
    assert [c.market_id for c in claimed] == ["KXMLBGAME-26JUN15LADNYM-LAD"]


def test_series_allowlist_classification():
    disc = MLBDiscovery()
    verdict, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXMLBGAME", "title": "MLB game"})
    assert verdict == "match"
    assert method == "allowlist"
