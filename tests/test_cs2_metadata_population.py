"""S2 fix: discovered CS2 markets get non-null title + a known market_type even
when Kalshi gives only a ticker (no human title) — the case that was leaving
subject="", title=null, market_type="unknown"."""

from niches.cs2.discovery import Cs2Discovery
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


def test_ticker_only_market_gets_populated_metadata():
    disc = Cs2Discovery(memory=_mem())
    meta = disc.extract_metadata(
        {"ticker": "KXCS2GAME-26JUN150430DXARSTR-DXA", "title": ""})
    assert meta is not None
    assert meta["market_type"] == "match_winner"
    assert meta["match_type"] == "match_winner"
    assert meta["subject"] == "DXA"
    assert meta["team_a"] == "DXA"
    assert meta["team_b"] == "RSTR"
    assert meta["title"]                      # not null/empty
    assert meta["matched_by"] == "ticker_parser"


def test_total_maps_ticker_only_market():
    disc = Cs2Discovery(memory=_mem())
    meta = disc.extract_metadata(
        {"market_id": "KXCS2TOTALMAPS-26JUN150430DXARSTR-2", "title": ""})
    assert meta["market_type"] == "total_maps"
    assert meta["title"]


def test_unparseable_ticker_is_surfaced_not_silent():
    mem = _mem()
    disc = Cs2Discovery(memory=mem)
    meta = disc.extract_metadata(
        {"ticker": "KXMYSTERY-XYZ", "title": ""})
    assert meta["market_type"] == "unknown"
    assert meta["matched_by"] == "ticker_unparseable"
    # The failure is recorded for observability rather than silently dropped.
    errors = mem.get_recent_errors()
    assert any("not parseable" in e["message"] for e in errors)
    mem.close()


def test_titled_market_still_uses_title_regex():
    disc = Cs2Discovery(memory=_mem())
    meta = disc.extract_metadata(
        {"ticker": "KXCS2-IEM-NAVI", "title": "NaVi vs G2 at IEM Cologne"})
    assert meta["match_type"] == "match_winner"
    assert meta["team_a"] == "NaVi"
    assert meta["team_b"] == "G2"
