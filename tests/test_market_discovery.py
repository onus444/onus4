"""Chess and esports discovery: claim_markets over a mock Kalshi catalog.

No network, no LLM — exercises the zero-cost passes (series ticker, category,
regex metadata) that must work even when the AI layer is off.
"""

import pytest

from niches.chess.discovery import ChessDiscovery
from niches.esports.discovery import EsportsDiscovery
from store.market_memory import MarketMemory


def _market(ticker, series, title, category="", subtitle="", volume=0,
            yes_bid=0.5, yes_ask=0.52, event=""):
    return {
        "ticker": ticker,
        "event_ticker": event or ticker.rsplit("-", 1)[0],
        "series_ticker": series,
        "title": title,
        "subtitle": subtitle,
        "category": category,
        "yes_bid": yes_bid,
        "yes_ask": yes_ask,
        "volume": volume,
        "close_time": "2026-06-20T22:00:00Z",
    }


@pytest.fixture
def catalog():
    return [
        _market("KXCHESSTT-25JUN17-CARLSEN", "KXCHESSTT",
                "Will Magnus Carlsen win Titled Tuesday?", category="Chess",
                volume=4200),
        _market("KXCHESSWCC-26-DING", "KXCHESSWCC",
                "FIDE World Chess Championship 2026 Winner", volume=9000),
        _market("KXCHESSMATCH-1", "KXCHESS",
                "Hikaru Nakamura vs Fabiano Caruana", volume=300),
        _market("KXCS2-IEM-NAVI", "KXCS2", "NaVi vs G2 at IEM Cologne",
                category="Esports", volume=15000),
        _market("KXLOL-WORLDS-T1", "KXLOL", "Will T1 win Worlds 2026?",
                volume=8000),
        _market("KXWEATHER-NYC", "KXWEATHER", "Will it rain in NYC tomorrow?",
                category="Weather", volume=100),
        _market("KXECON-CPI", "KXCPI", "CPI above 3% in June?",
                category="Economics", volume=5000),
    ]


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


# --------------------------------------------------------------- chess
def test_chess_claims_by_series_ticker(catalog, memory):
    disc = ChessDiscovery(matcher=None, memory=memory)
    claimed = {m.market_id for m in disc.claim_markets(catalog)}
    assert "KXCHESSTT-25JUN17-CARLSEN" in claimed   # series pass
    assert "KXCHESSWCC-26-DING" in claimed          # series pass
    assert "KXCHESSMATCH-1" in claimed              # KXCHESS prefix
    assert "KXWEATHER-NYC" not in claimed
    assert "KXECON-CPI" not in claimed


def test_chess_extracts_match_metadata(catalog, memory):
    disc = ChessDiscovery(matcher=None, memory=memory)
    by_id = {m.market_id: m for m in disc.claim_markets(catalog)}
    tt = by_id["KXCHESSTT-25JUN17-CARLSEN"]
    assert tt.metadata["player_a"] == "Magnus Carlsen"
    assert tt.metadata["tournament"] == "Titled Tuesday"
    match = by_id["KXCHESSMATCH-1"]
    assert match.metadata["market_type"] == "match_winner"
    assert match.metadata["player_a"] == "Hikaru Nakamura"
    assert match.metadata["player_b"] == "Fabiano Caruana"


def test_chess_category_alone_does_not_claim(memory):
    # Sprint 5 strict design: a non-allowlisted series is NOT claimed on the
    # category alone (category auto-claim was dropped). It only enters the niche
    # via the allowlist or LLM scope verification.
    disc = ChessDiscovery(matcher=None, memory=memory)
    cat_only = [_market("KXMYSTERY-1", "KXMYSTERY", "Some opaque event",
                        category="Chess Tournaments")]
    assert disc.claim_markets(cat_only) == []


def test_chess_dedups_across_passes(catalog, memory):
    disc = ChessDiscovery(matcher=None, memory=memory)
    claimed = disc.claim_markets(catalog)
    ids = [m.market_id for m in claimed]
    assert len(ids) == len(set(ids))


def test_discovery_never_raises_on_garbage(memory):
    disc = ChessDiscovery(matcher=None, memory=memory)
    # Missing keys everywhere — must degrade, not crash.
    assert disc.claim_markets([{}, {"title": None}, {"ticker": ""}]) == []


# -------------------------------------------------------------- esports
def test_esports_claims_cs2_only(catalog, memory):
    # Sprint 5: esports v1 is CS2-only. The CS2 series is claimed; LoL (out of
    # scope) and weather are not.
    disc = EsportsDiscovery(matcher=None, memory=memory)
    claimed = {m.market_id for m in disc.claim_markets(catalog)}
    assert "KXCS2-IEM-NAVI" in claimed
    assert "KXLOL-WORLDS-T1" not in claimed   # out of scope for v1
    assert "KXWEATHER-NYC" not in claimed


def test_esports_extracts_team_metadata(catalog, memory):
    disc = EsportsDiscovery(matcher=None, memory=memory)
    by_id = {m.market_id: m for m in disc.claim_markets(catalog)}
    navi = by_id["KXCS2-IEM-NAVI"]
    assert navi.metadata["team_a"] == "NaVi"
    assert navi.metadata["team_b"] == "G2"
    assert navi.metadata["match_type"] == "match_winner"


def test_keyword_fallback_when_llm_disabled(memory):
    """With no matcher, pass 3 still claims regex-parseable keyword candidates
    (a chess market in a non-seeded series with a chess-adjacent title)."""
    disc = ChessDiscovery(matcher=None, memory=memory)
    markets = [_market("KXRANDOM-1", "KXRANDOM",
                       "Carlsen vs Firouzja showdown")]
    claimed = disc.claim_markets(markets)
    assert len(claimed) == 1
    assert claimed[0].metadata["player_a"] == "Carlsen"
