"""S5: the curated KNOWN_TT_HANDLES crosswalk.

The auditor caught elite GMs resolving to 600-rated provisional stub accounts in
production. The curated map is the robust fix for the recurring Titled Tuesday
pool: it resolves to a verified canonical handle ahead of any LIVE (junk-prone)
lookup, and a junk surname-matching account can never be returned for a curated
name. Non-curated junk is still rejected by the credibility gate.
"""

import time

import pytest

from niches.chess.known_handles import KNOWN_TT_HANDLES, known_handle
from niches.chess.player_resolver import PlayerResolver
from store.market_memory import MarketMemory


def _elite_records(handle, rating=2680, games=5000):
    return [{"source": "chesscom", "record_type": "rating",
             "player": handle.lower(), "time_control": "blitz",
             "rating": rating, "games": games, "prov": False,
             "fetched_at": time.time()}]


def _junk_records():
    """A 600-rated, 1-game, provisional stub — the account the v1 path wrongly
    accepted for an elite GM."""
    return [{"source": "chesscom", "record_type": "rating", "player": "stub",
             "time_control": "blitz", "rating": 600, "games": 1, "prov": True,
             "fetched_at": time.time()}]


class HandleAwareSource:
    """Duck-typed Chess.com: returns the real elite account ONLY for the exact
    canonical handle, and a 600 junk stub for any other (surname-guess) lookup —
    exactly how the live site behaves. No ``get_titled_players`` attribute, so
    the resolver's titled-directory step skips it."""

    def __init__(self, elite_handle, rating=2680, name="chesscom"):
        self.name = name
        self._elite = elite_handle.lower()
        self._rating = rating
        self.queries = 0

    def get(self, query):
        self.queries += 1
        if query.get("kind") != "player":
            return []
        if str(query.get("username", "")).lower() == self._elite:
            return _elite_records(self._elite, self._rating)
        return _junk_records()


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


# ------------------------------------------------------- pure lookup
def test_known_handle_is_case_insensitive():
    assert known_handle("Sam Sevian") == "samsevian"
    assert known_handle("sam sevian") == "samsevian"
    assert known_handle("  Wesley So  ") == "gmwso"
    assert known_handle("Vincent Keymer") == "vincentkeymer"
    assert known_handle("Nobody RealPerson") is None
    assert known_handle("") is None


def test_curated_dict_holds_expected_elite_handles():
    assert KNOWN_TT_HANDLES["Wesley So"] == "gmwso"
    assert KNOWN_TT_HANDLES["Sam Sevian"] == "samsevian"
    assert KNOWN_TT_HANDLES["Vincent Keymer"] == "vincentkeymer"
    assert KNOWN_TT_HANDLES["Sina Movahed"] == "sinamovahed"
    # All handles are lowercase canonical (no spaces) — site-handle shaped.
    for handle in KNOWN_TT_HANDLES.values():
        assert handle == handle.lower()
        assert " " not in handle


# ------------------------------------------------------- resolver path
def test_curated_resolves_via_canonical_handle_lookup(memory):
    """Empty cache → fuzzy misses → the curated map resolves the name to its
    canonical handle and attaches ratings from a clean lookup of THAT handle."""
    src = HandleAwareSource("samsevian", rating=2680)
    resolver = PlayerResolver(memory=memory, chesscom=src)
    res = resolver.resolve("Sam Sevian")
    assert res is not None
    assert res["handle"] == "samsevian"
    assert res["source"] == "known_handle"
    assert res["blitz_rating"] == 2680


def test_curated_handle_beats_junk_surname_account(memory):
    """The surname guess ("sevian") would hit a 600 junk stub; the curated map
    pins the canonical handle so the junk account is never returned."""
    src = HandleAwareSource("gmwso", rating=3278)
    resolver = PlayerResolver(memory=memory, chesscom=src)
    res = resolver.resolve("Wesley So")
    assert res["handle"] == "gmwso"
    assert res["blitz_rating"] == 3278
    assert res["blitz_rating"] != 600


def test_non_curated_junk_surname_is_rejected(memory):
    """A name NOT in the curated pool whose only live answer is a 1-game
    provisional stub resolves to None (abstain), never the junk account."""

    class AllJunk:
        name = "chesscom"

        def get(self, query):
            return _junk_records() if query.get("kind") == "player" else []

    resolver = PlayerResolver(memory=memory, chesscom=AllJunk())
    assert resolver.resolve("Random Unknownperson") is None


def test_curated_persists_alias_for_instant_rehit(memory):
    src = HandleAwareSource("vincentkeymer", rating=3213)
    resolver = PlayerResolver(memory=memory, chesscom=src)
    first = resolver.resolve("Vincent Keymer")
    assert first["handle"] == "vincentkeymer"
    queries_after_first = src.queries
    again = resolver.resolve("Vincent Keymer")
    assert again["handle"] == "vincentkeymer"
    # Second resolve is served from the persisted alias — no new live queries.
    assert src.queries == queries_after_first
    assert again["source"] == "cache_canonical"
