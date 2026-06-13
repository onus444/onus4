"""Strict series allowlists — the Sprint 5 false-positive fix.

The denylist must block confirmed false positives (KXCODINGMODEL, KXTESLASEMI,
...) even when a keyword would otherwise match, and the keyword pass must NOT
claim markets directly — it only nominates a series for LLM verification.
"""

import pytest

from niches.chess.discovery import ChessDiscovery
from niches.esports.discovery import EsportsDiscovery


# ---------------------------------------------------------------- denylist
@pytest.mark.parametrize("ticker", [
    "KXCODINGMODEL", "KXTESLASEMI", "KXCODEAI", "KXESPORTSTEST",
    "KXEWCLEAGUEOFLEGENDS", "KXLOLGAME", "KXVALORANT", "KXDOTA2GAME",
    "KXCODGAME", "KXOVERWATCH",
])
def test_denylist_blocks_even_with_keyword(ticker):
    disc = EsportsDiscovery()
    # A title stuffed with CS2 keywords must NOT rescue a denylisted series.
    verdict, method, _ = disc.classify_series_cheap(
        {"series_ticker": ticker, "title": "CS2 counter-strike showdown",
         "category": "Esports"})
    assert verdict == "no_match"
    assert method == "denylist"


def test_denylisted_markets_never_claimed_in_fallback():
    disc = EsportsDiscovery()
    markets = [
        {"ticker": "KXCODINGMODEL-1", "series_ticker": "KXCODINGMODEL",
         "title": "Best CS2 counter-strike coding model 2026", "yes_bid": 0.5,
         "yes_ask": 0.52, "volume": 1000, "close_time": ""},
        {"ticker": "KXTESLASEMI-1", "series_ticker": "KXTESLASEMI",
         "title": "Tesla Semi deliveries — counter-strike?", "yes_bid": 0.5,
         "yes_ask": 0.52, "volume": 1000, "close_time": ""},
    ]
    assert disc.claim_markets(markets) == []


# --------------------------------------------------------------- allowlist
def test_allowlist_claims_immediately_no_llm():
    disc = EsportsDiscovery()
    verdict, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXCS2GAME", "title": "NaVi vs G2"})
    assert verdict == "match"
    assert method == "allowlist"


def test_keyword_is_only_a_hint_not_a_claim():
    # A CS2 keyword on a non-allowlisted ticker is a candidate for the LLM, not
    # a direct claim.
    disc = EsportsDiscovery()
    verdict, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXNEWCS2THING", "title": "Counter-Strike 2 invitational"})
    assert verdict == "hint"
    assert method == "keyword"


def test_chess_allowlist_seeded_from_observed_tickers():
    disc = ChessDiscovery()
    for tk in ("KXTITLEDTUESDAY", "KXCHESSWCC", "KXFIDERATING", "KXGCT",
               "KXCHESSOLYMPIAD", "KXCHESS"):
        assert disc.classify_series_cheap(
            {"series_ticker": tk, "title": ""})[0] == "match"


def test_unrelated_series_skipped_silently():
    # No keyword, not allow/deny → None (never reaches the LLM).
    for disc in (ChessDiscovery(), EsportsDiscovery()):
        assert disc.classify_series_cheap(
            {"series_ticker": "KXNBAFINALS", "title": "NBA Finals 2026",
             "category": "Sports"})[0] is None
