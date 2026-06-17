"""S5 (production path): ChessTournamentWinnerModel.predict() end-to-end.

The earlier resolver patch tested the resolver in isolation but the PRODUCTION
prediction path bypassed it — the tournament-winner model, on a resolver miss,
did a raw Lichess username guess and accepted ANY rating, which is how an elite
GM got priced off a 600-rated provisional stub. These integration tests exercise
the real ``predict()`` call chain (resolver included) and assert:

  * elite TT regulars resolve to their correct canonical handle + real rating;
  * an unresolvable subject falls back to a STRUCTURAL field base-rate prior
    (rating-independent ~1/field_size) with floor confidence — never priced off
    a junk rating, and never left at a 0.5 coin flip;
  * a 1-game provisional stub's rating never enters the prediction even when the
    surname matches (the field prior makes no strength claim).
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


def _assert_field_prior(pred):
    """The no-resolution fallback shape: a low, rating-independent base-rate
    prior with floor confidence — proving no junk rating leaked in and the
    market is anchored low rather than at a coin flip."""
    assert pred is not None
    assert pred.features["winrate_method"] == "field_prior_no_resolution"
    assert pred.features["player_handle"] is None
    assert pred.features["player_rating"] is None      # the 600 stub never enters
    assert pred.quant_prob < 0.05                      # low single-digit base rate
    assert pred.confidence == pytest.approx(0.05)      # tracked, never bet
    assert pred.model_name == "chess_tournament_winner_v2"


def test_unresolved_subject_falls_back_to_field_prior(memory):
    model = ChessTournamentWinnerModel(GlobalConfig())

    class NothingSource:
        name = "chesscom"

        def get(self, query):
            return []

    resolver = PlayerResolver(memory=memory, chesscom=NothingSource(),
                              config=GlobalConfig())
    context = {"memory": memory, "player_resolver": resolver}
    market = _market("Xyz Nonsensename")
    _assert_field_prior(model.predict(market, market.raw["metadata"], context))


def test_provisional_stub_rating_never_enters_prediction(memory):
    """A non-curated surname whose only live answer is a 1-game provisional
    stub: the resolver rejects it, so the model prices off the field base rate,
    NOT the 600-rated junk account (the exact production bug). The stub's rating
    must not appear anywhere in the prediction."""
    model = ChessTournamentWinnerModel(GlobalConfig())
    context = {"memory": memory, "player_resolver": _resolver(memory)}
    market = _market("Some Stubsurname")
    _assert_field_prior(model.predict(market, market.raw["metadata"], context))


def test_no_legacy_direct_lookup_bypass(memory):
    """With NO resolver in context there is still no direct-lookup fallback that
    would accept an unvalidated rating: the model emits the rating-independent
    field prior, proving the bypass is gone (player_rating stays None even
    though a live lichess source WOULD answer)."""
    model = ChessTournamentWinnerModel(GlobalConfig())
    market = _market("Wesley So")
    _assert_field_prior(model.predict(
        market, market.raw["metadata"],
        {"memory": memory, "lichess": EliteDirectory()}))
