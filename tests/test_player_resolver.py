"""Sprint 7 §5a: PlayerResolver — cache hit/miss, success, negative caching,
retry-after window."""

import time

import pytest

from data_sources.base import DataSource
from niches.chess.player_resolver import PlayerResolver
from store.market_memory import MarketMemory


class CountingSource(DataSource):
    """Resolves exactly one handle; counts how many live queries it served."""

    def __init__(self, name, handle, rating=2700):
        self.name = name
        super().__init__()
        self._handle = handle.lower()
        self._rating = rating
        self.queries = 0

    def fetch(self, query):
        self.queries += 1
        return query

    def normalize(self, raw):
        if raw.get("kind") == "player" and \
                str(raw.get("username", "")).lower() == self._handle:
            return [{"source": self.name, "record_type": "rating",
                     "player": self._handle, "time_control": "blitz",
                     "rating": self._rating, "fetched_at": time.time()}]
        return []


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def test_cache_hit_skips_sources(memory):
    memory.set_player_handle("Wesley So", handle="GMWSO", platform="chesscom",
                             blitz_rating=2950)
    src = CountingSource("chesscom", "gmwso", 2950)
    resolver = PlayerResolver(memory=memory, chesscom=src)
    res = resolver.resolve("Wesley So")
    assert res["handle"] == "GMWSO"
    assert res["blitz_rating"] == 2950
    assert src.queries == 0          # served entirely from cache


def test_cache_miss_then_live_success_persists(memory):
    src = CountingSource("lichess", "Hikaru", 3200)
    resolver = PlayerResolver(memory=memory, lichess=src)
    res = resolver.resolve("Hikaru")
    assert res is not None
    assert res["handle"] == "Hikaru"
    assert res["blitz_rating"] == 3200
    # Persisted: a second resolve is a cache hit (no new queries).
    before = src.queries
    again = resolver.resolve("Hikaru")
    assert again["handle"] == "Hikaru"
    assert src.queries == before


def test_negative_caching_records_failure(memory):
    src = CountingSource("lichess", "SomebodyElse")
    resolver = PlayerResolver(memory=memory, lichess=src)
    assert resolver.resolve("Totally Unknown Person") is None
    row = memory.get_player_handle("Totally Unknown Person")
    assert row is not None
    assert row["handle"] is None     # negative cache entry
    assert row["fail_count"] == 1


def test_negative_cache_increments_fail_count_when_stale(memory):
    src = CountingSource("lichess", "SomebodyElse")
    # ttl=0 → every negative is immediately 'stale', so it re-resolves and
    # increments fail_count each time.
    resolver = PlayerResolver(memory=memory, lichess=src, config=_cfg(0))
    resolver.resolve("Ghost Player")
    resolver.resolve("Ghost Player")
    row = memory.get_player_handle("Ghost Player")
    assert row["fail_count"] == 2


def test_retry_after_window_serves_negative_without_querying(memory):
    src = CountingSource("lichess", "SomebodyElse")
    resolver = PlayerResolver(memory=memory, lichess=src, config=_cfg(7))
    resolver.resolve("Ghost Player")           # first miss → 1 query attempt
    q_after_first = src.queries
    # Inside the 7-day window: a repeat returns None WITHOUT re-querying.
    assert resolver.resolve("Ghost Player") is None
    assert src.queries == q_after_first


def test_surname_search_fallback(memory):
    # A bootstrapped titled player keyed by display name with a surname.
    memory.set_player_handle("GM Wesley So", handle="GMWSO",
                             platform="chesscom", blitz_rating=2950)
    resolver = PlayerResolver(memory=memory)     # no live sources
    res = resolver.resolve("Wesley So")
    assert res is not None
    assert res["handle"] == "GMWSO"


class _cfg:
    def __init__(self, ttl_days):
        self.player_resolver_negative_ttl_days = ttl_days
