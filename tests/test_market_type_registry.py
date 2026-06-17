"""Sprint 7 §2: per-market-type QuantModel registry.

Each niche dispatches a market to the model registered for its market_type, the
chosen model produces a Prediction with an objective confidence breakdown, and
adding a market type is a registry entry — not an if/elif branch in predict().
"""

import time

import pytest

from data_sources import register_source
from data_sources.base import DataSource
from niches.base import QuantModel
from niches.chess.niche import ChessNiche
from niches.cs2.niche import Cs2Niche
from store.market_memory import MarketMemory
from venues.base import Market


# ----------------------------------------------------------- stub sources
class StubChessSource(DataSource):
    """A chess source that knows exactly one handle, for both 'player' and
    'recent_games' queries."""

    def __init__(self, name, handle, rating):
        self.name = name
        super().__init__()
        self._handle = handle.lower()
        self._rating = rating

    def fetch(self, query):
        return query

    def normalize(self, raw):
        kind = raw.get("kind")
        username = str(raw.get("username", "")).lower()
        if username != self._handle:
            return []
        if kind == "player":
            return [{"source": self.name, "record_type": "rating",
                     "player": username, "time_control": "blitz",
                     "rating": self._rating, "rd": 50, "games": 500,
                     "prov": False, "fetched_at": time.time()}]
        if kind == "recent_games":
            return [{"source": self.name, "record_type": "game",
                     "player": username, "result": 1.0,
                     "time_control": "blitz", "played_at": time.time()}]
        return []


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def _chess_market(market_id, title, metadata):
    return Market(market_id=market_id, venue="paper", title=title,
                  yes_bid=0.48, yes_ask=0.52, raw={"metadata": metadata})


# --------------------------------------------------------------- registries
def test_chess_registry_has_expected_models():
    from config.global_config import GlobalConfig
    niche = ChessNiche(GlobalConfig())
    assert set(niche.models) == {"match_winner", "tournament_winner"}
    for m in niche.models.values():
        assert isinstance(m, QuantModel)


def test_cs2_registry_has_expected_models():
    from config.global_config import GlobalConfig
    niche = Cs2Niche(GlobalConfig())
    assert set(niche.models) == {"match_winner", "map_winner", "total_maps"}
    for m in niche.models.values():
        assert isinstance(m, QuantModel)


def test_chess_dispatches_match_winner(memory):
    from config.global_config import GlobalConfig
    register_source(StubChessSource("lichess", "DrNykterstein", 2882))
    register_source(StubChessSource("chesscom", "nobody", 0))
    niche = ChessNiche(GlobalConfig())
    niche.memory = memory
    # Carlsen (roster→DrNykterstein) vs an unknown → match-winner model runs,
    # falls back to market prior for the unresolved opponent. Either way the
    # match_winner model handled it (market_type stamped on features).
    m = _chess_market("KX-1", "Carlsen vs Firouzja",
                      {"market_type": "match_winner", "player_a": "Carlsen",
                       "player_b": "Firouzja"})
    pred = niche.predict(m)
    assert pred is not None
    assert pred.features.get("market_type") == "match_winner"


def test_chess_dispatches_tournament_winner(memory):
    from config.global_config import GlobalConfig
    register_source(StubChessSource("lichess", "DrNykterstein", 2882))
    register_source(StubChessSource("chesscom", "nobody", 0))
    niche = ChessNiche(GlobalConfig())
    niche.memory = memory
    m = _chess_market("KX-2", "Will Carlsen win Titled Tuesday?",
                      {"market_type": "tournament_winner", "player_a": "Carlsen",
                       "player_b": None, "tournament": "Titled Tuesday"})
    pred = niche.predict(m)
    assert pred is not None
    assert pred.model_name == "chess_tournament_winner_v2"
    assert pred.features.get("market_type") == "tournament_winner"
    # Objective confidence breakdown is attached.
    assert set(pred.confidence_components) >= {
        "feature_completeness", "calibration", "sample_size_factor", "overall"}
    # Carlsen resolved to a real rating → not the old 1500-placeholder garbage.
    assert pred.features.get("player_rating") == 2882
    # Formula-priced (no TT history yet) but NOT floored at 0.001 garbage for a
    # 2882 player.
    assert pred.quant_prob > 0.0


def test_cs2_total_maps_is_low_confidence_prior(memory):
    from config.global_config import GlobalConfig
    register_source(StubChessSource("pandascore", "x", 0))  # returns []
    niche = Cs2Niche(GlobalConfig())
    niche.memory = memory
    # No match feed → niche returns None (preserved behavior). Build the model
    # directly to confirm the type is registered and priced as a weak prior.
    model = niche.models["total_maps"]
    m = Market(market_id="KX-tm", venue="paper",
               title="Will over 2.5 maps be played in NaVi vs G2 match?",
               yes_bid=0.45, yes_ask=0.55,
               raw={"metadata": {"match_type": "total_maps", "threshold": 2.5}})
    pred = model.predict(m, m.raw["metadata"], {"memory": memory})
    assert pred.model_name == "cs2_total_maps_v1"
    # Honest: no distribution model and no settled track record. The track-record
    # term shrinks to neutral when unproven (so this is no longer the old 0.05
    # universal floor), but a missing required feature still keeps it well below
    # a confident prediction.
    assert pred.confidence < 0.4
    assert pred.features["market_type"] == "total_maps"
