"""PlayerResolver v2 (chess_player_resolver_v2): prefers the cached titled-player
crosswalk over arbitrary Chess.com lookups, and validates elite-credibility
before accepting a direct match — so an elite GM never resolves to a 1-game
provisional stub account.
"""

import time

import pytest

from niches.chess.player_resolver import PlayerResolver
from store.market_memory import MarketMemory


class FakeSource:
    """Duck-typed data source: returns a fixed record set for player lookups and
    counts how many live queries it served. No ``get_titled_players`` attribute,
    so the resolver's titled-directory step skips it."""

    def __init__(self, records, name="chesscom"):
        self.name = name
        self.records = records
        self.queries = 0

    def get(self, query):
        self.queries += 1
        if query.get("kind") == "player":
            return list(self.records)
        return []


def _stub_records():
    """A 600-rated, 1-game, provisional account — the non-credible stub the v1
    resolver wrongly accepted."""
    return [{"source": "chesscom", "record_type": "rating", "player": "sevian",
             "time_control": "blitz", "rating": 600, "games": 1, "prov": True,
             "fetched_at": time.time()}]


def _elite_records(handle, rating=2700, games=5000):
    return [{"source": "chesscom", "record_type": "rating",
             "player": handle.lower(), "time_control": "blitz",
             "rating": rating, "games": games, "prov": False,
             "fetched_at": time.time()}]


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


# --------------------------------------------------------- canonical cache
def test_exact_cached_display_name_is_canonical(memory):
    memory.set_player_handle("Sam Sevian", handle="samsevian",
                             platform="chesscom", blitz_rating=2700)
    resolver = PlayerResolver(memory=memory)
    res = resolver.resolve("Sam Sevian")
    assert res is not None
    assert res["handle"] == "samsevian"
    assert res["source"] == "cache_canonical"
    assert res["confidence"] == 1.0


def test_fuzzy_resolves_elite_gm_to_canonical_handle(memory):
    # Bootstrap stores titled handles keyed by handle (display_name == handle).
    memory.upsert_player_handle("vincentkeymer", _elite_records("vincentkeymer",
                                                                rating=2750))
    resolver = PlayerResolver(memory=memory)
    res = resolver.resolve("Vincent Keymer")
    assert res is not None
    assert res["handle"] == "vincentkeymer"
    assert res["source"] == "cache_fuzzy"
    # The fuzzy match is persisted as an alias → next lookup is an exact hit.
    again = resolver.resolve("Vincent Keymer")
    assert again["handle"] == "vincentkeymer"
    assert again["source"] == "cache_canonical"


def test_does_not_fall_back_to_stub_when_canonical_in_cache(memory):
    # Canonical titled handle is cached AND a stub source would answer a direct
    # lookup. The resolver must return the canonical handle and never touch the
    # stub source.
    memory.upsert_player_handle("magnuscarlsen",
                                _elite_records("magnuscarlsen", rating=2850))
    stub = FakeSource(_stub_records())
    resolver = PlayerResolver(memory=memory, chesscom=stub)
    res = resolver.resolve("Magnus Carlsen")
    assert res["handle"] == "magnuscarlsen"
    assert res["source"] in ("cache_canonical", "cache_fuzzy")
    assert stub.queries == 0          # the stub account was never consulted


# ------------------------------------------------------- credibility gate
def test_non_credible_candidate_is_rejected(memory):
    # No cache; the only live answer is a 600-rated 1-game provisional stub.
    stub = FakeSource(_stub_records())
    resolver = PlayerResolver(memory=memory, chesscom=stub)
    assert resolver.resolve("Sevian") is None     # rejected, not returned


def test_negative_cache_set_on_irrecoverable_name(memory):
    stub = FakeSource(_stub_records())
    resolver = PlayerResolver(memory=memory, chesscom=stub)
    resolver.resolve("Nonexistent Stubperson")
    row = memory.get_player_handle("Nonexistent Stubperson")
    assert row is not None
    assert row["handle"] is None              # negative cache entry
    assert row["fail_count"] == 1
    assert row["last_failed_at"]              # stamped


def test_credible_direct_lookup_is_accepted_and_persisted(memory):
    # A genuinely elite account (2700, 5000 games, non-provisional) passes.
    elite = FakeSource(_elite_records("realgmaccount"))
    resolver = PlayerResolver(memory=memory, chesscom=elite)
    res = resolver.resolve("Real Gmaccount")
    assert res is not None
    assert res["source"] == "chesscom_validated"
    # Persisted → a second resolve is an exact cache hit (no new queries).
    before = elite.queries
    again = resolver.resolve("Real Gmaccount")
    assert again["source"] == "cache_canonical"
    assert elite.queries == before


def test_is_elite_credible_rules():
    resolver = PlayerResolver()
    # No ratings → reject.
    assert not resolver._is_elite_credible({"blitz_rating": None,
                                            "rapid_rating": None,
                                            "classical_rating": None})
    # Below 1800 → reject.
    assert not resolver._is_elite_credible({"blitz_rating": 600})
    # Too few games (known) → reject.
    assert not resolver._is_elite_credible({"blitz_rating": 2600,
                                            "total_games": 3})
    # All provisional → reject.
    assert not resolver._is_elite_credible({"blitz_rating": 2600,
                                            "total_games": 100,
                                            "all_provisional": True})
    # Elite with history → accept.
    assert resolver._is_elite_credible({"blitz_rating": 2600,
                                        "total_games": 100})
    # Unknown game count (None) is not a rejection on its own.
    assert resolver._is_elite_credible({"blitz_rating": 2600,
                                        "total_games": None})
