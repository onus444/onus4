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
# Sprint 5: classify_series_cheap returns "match" (allowlist), "no_match"
# (denylist), "hint" (keyword candidate → LLM), or None (skip silently).
def test_chess_cheap_classify_allowlist():
    disc = ChessDiscovery()
    cls, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXCHESSTT", "title": "Titled Tuesday"})
    assert cls == "match"
    assert method == "allowlist"


def test_chess_cheap_classify_keyword_is_hint_not_match():
    # A chess keyword no longer claims directly — it queues the series for LLM
    # scope verification.
    disc = ChessDiscovery()
    cls, method, _ = disc.classify_series_cheap(
        {"series_ticker": "KXZZZ", "title": "Some Grandmaster Showdown"})
    assert cls == "hint"
    assert method == "keyword"


def test_chess_cheap_classify_unrelated_is_none():
    disc = ChessDiscovery()
    cls, _, _ = disc.classify_series_cheap(
        {"series_ticker": "KXNBA", "title": "NBA Finals", "category": "Sports"})
    assert cls is None


def test_esports_cheap_classify_cs2_only():
    disc = EsportsDiscovery()
    # CS2 allowlist → match.
    assert disc.classify_series_cheap(
        {"series_ticker": "KXCS2", "title": "CS2 Major"})[0] == "match"
    # CS2 keyword on an unknown ticker → hint (LLM verifies scope).
    assert disc.classify_series_cheap(
        {"series_ticker": "KXZZZ", "title": "Counter-Strike showdown"})[0] == "hint"
    # Out-of-scope game series → denylist → no_match.
    assert disc.classify_series_cheap(
        {"series_ticker": "KXVALORANT", "title": "Valorant Champions"})[0] == "no_match"
    # Unrelated → None.
    assert disc.classify_series_cheap(
        {"series_ticker": "KXWEATHER", "title": "Rain in NYC"})[0] is None


def test_esports_denylist_blocks_false_positives():
    # The confirmed false positives are skipped even though a keyword could
    # otherwise pull them in.
    disc = EsportsDiscovery()
    for tk in ("KXCODINGMODEL", "KXTESLASEMI", "KXESPORTSTEST"):
        cls, method, _ = disc.classify_series_cheap(
            {"series_ticker": tk, "title": "CS2 best coding counter-strike model"})
        assert cls == "no_match"
        assert method == "denylist"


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

    def classify_series(self, niche_name, series, budget=None,
                        scope_definition=None):
        self.calls += 1
        self.scope_seen = scope_definition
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
                           newly_classified=0, new_count=0):
        self.discoveries.append((niche, markets, series_matched, newly_classified))


def _mkt(ticker, series, title, volume=1000):
    return {"ticker": ticker, "event_ticker": series + "-EVT",
            "series_ticker": series, "title": title, "category": "Chess",
            "yes_bid": 0.5, "yes_ask": 0.55, "volume": volume,
            "close_time": "2026-06-20T22:00:00Z"}


def _coord(config, memory, matcher, reporter):
    series = [
        {"series_ticker": "KXCHESSTT", "title": "Titled Tuesday",
         "category": "Chess"},                          # allowlist match
        {"series_ticker": "KXGCT", "title": "Grand Chess Tour",
         "category": ""},                               # allowlist match
        {"series_ticker": "KXMYSTERY", "title": "Mystery Chess Cup",
         "category": ""},                               # keyword hint → LLM
        {"series_ticker": "KXNBA", "title": "NBA Finals",
         "category": "Sports"},                         # no keyword → skipped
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
    })
    reporter = FakeReporter()
    coord, catalog = _coord(config, memory, matcher, reporter)

    results = coord.discover()
    chess = results["chess"]

    # Two allowlist matches + one LLM-verified hint = 3 matched series.
    assert {sm.series_ticker for sm in chess.series_matched} == {
        "KXCHESSTT", "KXGCT", "KXMYSTERY"}
    assert {m.market_id for m in chess.markets} == {
        "KXCHESSTT-1", "KXGCT-1", "KXMYSTERY-1"}
    # Only the keyword hint reached the LLM — NOT the unrelated KXNBA series.
    assert matcher.calls == 1
    assert matcher.seen[0] == ["KXMYSTERY"]
    assert memory.get_series_classification("KXMYSTERY", "chess")["classification"] == "match"
    # KXNBA was skipped silently — never sent to the LLM, not cached.
    assert memory.get_series_classification("KXNBA", "chess") is None
    assert chess.newly_classified == 1
    memory.close()


def test_coordinator_verified_hint_joins_allowlist(config):
    """An LLM-verified hint is added to the running allowlist so the next cycle
    claims it for free (zero LLM calls)."""
    config.ai_enabled = True
    memory = MarketMemory(":memory:")
    matcher = FakeMatcher({
        "KXMYSTERY": {"is_match": True, "confidence": 0.94, "reasoning": "x"},
    })
    reporter = FakeReporter()
    coord, _ = _coord(config, memory, matcher, reporter)

    coord.discover()
    assert matcher.calls == 1
    # Second run: KXMYSTERY is cached AND on the running allowlist → ZERO calls.
    coord.discover()
    assert matcher.calls == 1
    assert "KXMYSTERY" in coord.discoveries["chess"].SERIES_ALLOWLIST
    memory.close()


def test_coordinator_degrades_without_llm(config):
    config.ai_enabled = False
    memory = MarketMemory(":memory:")
    matcher = FakeMatcher({}, enabled=False)
    reporter = FakeReporter()
    coord, _ = _coord(config, memory, matcher, reporter)

    chess = coord.discover()["chess"]
    # Allowlist matches still work; the keyword hint simply isn't classified.
    assert {sm.series_ticker for sm in chess.series_matched} == {
        "KXCHESSTT", "KXGCT"}
    assert matcher.calls == 0
    memory.close()
