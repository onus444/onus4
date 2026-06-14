"""S5 (production path): ChessTournamentWinnerModel.predict() end-to-end.

The earlier resolver patch tested the resolver in isolation but the PRODUCTION
prediction path bypassed it — the tournament-winner model, on a resolver miss,
did a raw Lichess username guess and accepted ANY rating, which is how an elite
GM got priced off a 600-rated provisional stub. These integration tests exercise
the real ``predict()`` call chain (resolver included) and assert:

  * elite TT regulars resolve to their correct canonical handle + real rating;
  * an unresolvable subject makes the model ABSTAIN (return None), not fabricate;
  * a 1-game provisional stub is rejected even when the surname matches.
"""

import time

import pytest

from config.global_config import GlobalConfig
from niches.chess.models.tournament_winner import ChessTournamentWinnerModel
from niches.chess.player_resolver import PlayerResolver
from store.market_memory import MarketMemory
from venues.base import Market

# canonical handle -> real-ish blitz rating
ELITE = {
    "samsevian": 2680,
    "vincentkeymer": 3213,
    "gmwso": 3278,
    "sinamovahed": 2600,
    "rasmussvane": 2700,
    "vladimirovich9000": 2800,
    "tabatabaei": 2750,
}

# market display name -> canonical handle (the curated TT pool)
SUBJECTS = {
    "Sam Sevian": "samsevian",
    "Vincent Keymer": "vincentkeymer",
    "Wesley So": "gmwso",
    "Sina Movahed": "sinamovahed",
    "Rasmus Svane": "rasmussvane",
    "Vladislav Artemiev": "vladimirovich9000",
    "Seyyed Mohammad Amin Tabatabaei": "tabatabaei",
}


class EliteDirectory:
    """Chess.com stand-in that knows every elite canonical handle and returns a
    600 junk stub for anything else. No ``get_titled_players`` attribute."""

    name = "chesscom"

    def __init__(self):
        self.queries = 0

    def get(self, query):
        self.queries += 1
        if query.get("kind") != "player":
            return []
        u = str(query.get("username", "")).lower()
        if u in ELITE:
            return [{"source": "chesscom", "record_type": "rating", "player": u,
                     "time_control": "blitz", "rating": ELITE[u], "games": 5000,
                     "prov": False, "fetched_at": time.time()}]
        # Any surname guess hits a junk 1-game provisional stub.
        return [{"source": "chesscom", "record_type": "rating", "player": u,
                 "time_control": "blitz", "rating": 600, "games": 1,
                 "prov": True, "fetched_at": time.time()}]


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def _resolver(memory):
    return PlayerResolver(memory=memory, chesscom=EliteDirectory(),
                          config=GlobalConfig())


def _market(name):
    handle_id = name.replace(" ", "")
    return Market(market_id=f"KXCHESSTT-{handle_id}", venue="paper",
                  title=f"Will {name} win Titled Tuesday?",
                  yes_bid=0.04, yes_ask=0.07,
                  raw={"metadata": {"player_a": name,
                                    "tournament": "Titled Tuesday",
                                    "market_type": "tournament_winner"}})


def test_elite_regulars_resolve_to_correct_handle(memory):
    model = ChessTournamentWinnerModel(GlobalConfig())
    context = {"memory": memory, "player_resolver": _resolver(memory)}
    for name, handle in SUBJECTS.items():
        market = _market(name)
        pred = model.predict(market, market.raw["metadata"], context)
        assert pred is not None, f"{name} should resolve, not abstain"
        assert pred.features["player_handle"] == handle, name
        assert pred.features["player_rating"] == ELITE[handle], name
        # A resolved elite player is NEVER floored at the 0.001 garbage value.
        assert pred.quant_prob > 0.001
        assert pred.model_name == "chess_tournament_winner_v2"


def test_unresolved_subject_makes_model_abstain(memory):
    model = ChessTournamentWinnerModel(GlobalConfig())

    class NothingSource:
        name = "chesscom"

        def get(self, query):
            return []

    resolver = PlayerResolver(memory=memory, chesscom=NothingSource(),
                              config=GlobalConfig())
    context = {"memory": memory, "player_resolver": resolver}
    market = _market("Xyz Nonsensename")
    assert model.predict(market, market.raw["metadata"], context) is None


def test_provisional_stub_is_rejected_end_to_end(memory):
    """A non-curated surname whose only live answer is a 1-game provisional
    stub: the resolver rejects it, so the model abstains rather than pricing off
    a 600-rated junk account (the exact production bug)."""
    model = ChessTournamentWinnerModel(GlobalConfig())
    context = {"memory": memory, "player_resolver": _resolver(memory)}
    market = _market("Some Stubsurname")
    assert model.predict(market, market.raw["metadata"], context) is None


def test_no_legacy_direct_lookup_bypass(memory):
    """With NO resolver in context the model must abstain — there is no longer a
    direct-lookup fallback that would accept an unvalidated rating."""
    model = ChessTournamentWinnerModel(GlobalConfig())
    market = _market("Wesley So")
    # context without a player_resolver (and with a live lichess source that
    # WOULD answer) — the model must still abstain, proving the bypass is gone.
    assert model.predict(market, market.raw["metadata"],
                         {"memory": memory, "lichess": EliteDirectory()}) is None
