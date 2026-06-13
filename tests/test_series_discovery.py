"""Series-first discovery: the Sprint 4 cost fix.

Covers the series_classifications memory table, the cheap per-niche
classification passes, and the DiscoveryCoordinator end-to-end — including the
guarantee that a second run makes ZERO LLM calls (everything cached).
"""

import pytest

from discovery.market_discovery import DiscoveryCoordinator
from niches.chess.discovery import ChessDiscovery
from niches.esports.discovery import EsportsDiscovery
from store.market_memory import MarketMemory


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


# ---------------------------------------------- series classification table
def test_series_classification_roundtrip(memory):
    assert memory.get_series_classification("KXCHESSTT", "chess") is None
    memory.set_series_classification("KXCHESSTT", "chess", "match", 0.95,
                                     "llm", "Titled Tuesday is chess")
    row = memory.get_series_classification("KXCHESSTT", "chess")
    assert row["classification"] == "match"
    assert row["confidence"] == pytest.approx(0.95)
    assert row["method"] == "llm"


def test_series_classification_upserts_in_place(memory):
    memory.set_series_classification("KXX", "chess", "no_match", 0.6, "llm", "a")
    memory.set_series_classification("KXX", "chess", "match", 0.9, "llm", "b")
    row = memory.get_series_classification("KXX", "chess")
    assert row["classification"] == "match"
    assert len(memory.get_classified_series("chess", "match")) == 1
    assert memory.get_classified_series("chess", "no_match") == []


def test_get_classified_series_filters_by_verdict(memory):
    memory.set_series_classification("A", "chess", "match", 0.9, "keyword", "")
    memory.set_series_classification("B", "chess", "no_match", 0.9, "llm", "")
    memory.set_series_classification("C", "esports", "match", 0.9, "keyword", "")
    assert {r["series_ticker"] for r in
            memory.get_classified_series("chess", "match")} == {"A"}


# -------------------------------------------------- cheap classification
def test_chess_cheap_classify_known_prefix():
    disc = ChessDiscovery()
    cls, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXCHESSTT", "title": "Titled Tuesday"})
    assert cls == "match"
    assert method == "keyword"


def test_chess_cheap_classify_category():
    disc = ChessDiscovery()
    cls, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXMYSTERY", "title": "Some Event",
         "category": "Chess"})
    assert cls == "match"
    assert method == "category"


def test_chess_cheap_classify_keyword_title():
    disc = ChessDiscovery()
    cls, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXZZZ", "title": "Grand Chess Tour 2026"})
    assert cls == "match"
    assert method == "keyword"


def test_chess_cheap_classify_ambiguous_is_none():
    disc = ChessDiscovery()
    cls, _, _ = disc.classify_series_cheap(
        {"series_ticker": "KXNBA", "title": "NBA Finals", "category": "Sports"})
    assert cls is None


def test_esports_cheap_classify():
    disc = EsportsDiscovery()
    assert disc.classify_series_cheap(
        {"series_ticker": "KXCS2", "title": "CS2 Major"})[0] == "match"
    assert disc.classify_series_cheap(
        {"series_ticker": "KXVCT", "title": "Valorant Champions"})[0] == "match"
    assert disc.classify_series_cheap(
        {"series_ticker": "KXWEATHER", "title": "Rain in NYC"})[0] is None


# ----------------------------------------------------- the coordinator
class FakeCatalog:
    def __init__(self, series, markets_by_series):
        self.series = series
        self.markets_by_series = markets_by_series
        self.series_fetches = 0
        self.market_fetches = []

    def get_all_series(self):
        self.series_fetches += 1
        return list(self.series)

    def get_series_markets(self, series_ticker):
        self.market_fetches.append(series_ticker)
        return list(self.markets_by_series.get(series_ticker, []))


class FakeMatcher:
    def __init__(self, results, enabled=True):
        self.results = results       # by series_ticker -> classification dict
        self._enabled = enabled
        self.calls = 0
        self.seen = []

    @property
    def enabled(self):
        return self._enabled

    def classify_series(self, niche_name, series, budget=None):
        self.calls += 1
        self.seen.append([s["series_ticker"] for s in series])
        out = []
        for s in series:
            r = self.results.get(s["series_ticker"])
            if r is not None:
                out.append({"series_ticker": s["series_ticker"], **r})
        return out


class FakeReporter:
    def __init__(self):
        self.discoveries = []
        self.new_markets = []

    def discovery_complete(self, niche, markets, series_matched=None,
                           newly_classified=0):
        self.discoveries.append((niche, markets, series_matched, newly_classified))

    def new_market_found(self, niche, market):
        self.new_markets.append((niche, market.market_id))


def _mkt(ticker, series, title, volume=1000):
    return {"ticker": ticker, "event_ticker": series + "-EVT",
            "series_ticker": series, "title": title, "category": "Chess",
            "yes_bid": 0.5, "yes_ask": 0.55, "volume": volume,
            "close_time": "2026-06-20T22:00:00Z"}


def _coord(config, memory, matcher, reporter):
    series = [
        {"series_ticker": "KXCHESSTT", "title": "Titled Tuesday",
         "category": "Chess"},                          # cheap match (prefix)
        {"series_ticker": "KXGCT", "title": "Grand Chess Tour",
         "category": ""},                               # cheap match (keyword)
        {"series_ticker": "KXMYSTERY", "title": "Mystery Cup",
         "category": ""},                               # ambiguous → LLM
        {"series_ticker": "KXNBA", "title": "NBA Finals",
         "category": "Sports"},                         # ambiguous → LLM no_match
    ]
    markets = {
        "KXCHESSTT": [_mkt("KXCHESSTT-1", "KXCHESSTT",
                           "Will Magnus Carlsen win Titled Tuesday?", 32000)],
        "KXGCT": [_mkt("KXGCT-1", "KXGCT", "Grand Chess Tour winner", 4000)],
        "KXMYSTERY": [_mkt("KXMYSTERY-1", "KXMYSTERY",
                           "Carlsen vs Firouzja", 9000)],
    }
    catalog = FakeCatalog(series, markets)
    discoveries = {"chess": ChessDiscovery(memory=memory)}
    return DiscoveryCoordinator(catalog, discoveries, memory, matcher=matcher,
                               reporter=reporter, config=config), catalog


def test_coordinator_series_first_flow(config):
    config.ai_enabled = True
    memory = MarketMemory(":memory:")
    matcher = FakeMatcher({
        "KXMYSTERY": {"is_match": True, "confidence": 0.94,
                      "reasoning": "Carlsen vs Firouzja is chess"},
        "KXNBA": {"is_match": False, "confidence": 0.99,
                  "reasoning": "basketball"},
    })
    reporter = FakeReporter()
    coord, catalog = _coord(config, memory, matcher, reporter)

    results = coord.discover()
    chess = results["chess"]

    # Two cheap matches + one LLM match = 3 matched series, 3 markets.
    assert {sm.series_ticker for sm in chess.series_matched} == {
        "KXCHESSTT", "KXGCT", "KXMYSTERY"}
    assert {m.market_id for m in chess.markets} == {
        "KXCHESSTT-1", "KXGCT-1", "KXMYSTERY-1"}
    # Only ONE LLM batch call (the ambiguous remainder), not one per series.
    assert matcher.calls == 1
    assert sorted(matcher.seen[0]) == ["KXMYSTERY", "KXNBA"]
    # Both LLM verdicts cached (match AND no_match).
    assert memory.get_series_classification("KXMYSTERY", "chess")["classification"] == "match"
    assert memory.get_series_classification("KXNBA", "chess")["classification"] == "no_match"
    assert chess.newly_classified == 2
    memory.close()


def test_coordinator_second_run_makes_zero_llm_calls(config):
    config.ai_enabled = True
    memory = MarketMemory(":memory:")
    matcher = FakeMatcher({
        "KXMYSTERY": {"is_match": True, "confidence": 0.94, "reasoning": "x"},
        "KXNBA": {"is_match": False, "confidence": 0.99, "reasoning": "y"},
    })
    reporter = FakeReporter()
    coord, catalog = _coord(config, memory, matcher, reporter)

    coord.discover()
    assert matcher.calls == 1
    # Second run: every series is cached → ZERO LLM calls.
    coord.discover()
    assert matcher.calls == 1   # unchanged
    memory.close()


def test_coordinator_degrades_without_llm(config):
    config.ai_enabled = False
    memory = MarketMemory(":memory:")
    matcher = FakeMatcher({}, enabled=False)
    reporter = FakeReporter()
    coord, _ = _coord(config, memory, matcher, reporter)

    chess = coord.discover()["chess"]
    # Cheap matches still work; ambiguous series simply aren't classified.
    assert {sm.series_ticker for sm in chess.series_matched} == {
        "KXCHESSTT", "KXGCT"}
    assert matcher.calls == 0
    memory.close()
