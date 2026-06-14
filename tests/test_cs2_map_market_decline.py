"""S4: CS2 map-level markets decline-to-differentiate.

The only registered CS2 quant is the match-level Elo, which returns ~0.50 for
every map market and burns AI budget for zero predictive value. Until a per-map
model exists, KXCS2MAP markets are explicitly DECLINED: the model sets
``decline_reason``/``ai_should_skip``, the AI orchestrator passes them through
untouched (no LLM call), and the edge engine refuses them with
``declined_map_market_no_model`` instead of the misleading ``no_quotes``.
"""

import pytest

from config.global_config import GlobalConfig
from edge.edge_engine import EdgeEngine
from engine.ai_orchestrator import AIOrchestrator
from niches.cs2.models.map_winner import DECLINE_REASON, Cs2MapWinnerModel
from niches.cs2.niche import Cs2Niche
from store.market_memory import MarketMemory
from venues.base import Market


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


def _declined_prediction():
    model = Cs2MapWinnerModel(GlobalConfig())
    market = Market(market_id="KXCS2MAP-IEM", venue="paper",
                    title="Will NaVi win map 2?", yes_bid=0.48, yes_ask=0.52,
                    raw={"metadata": {"map_number": 2}})
    return model.predict(market, market.raw["metadata"], {"memory": None}), market


# ------------------------------------------------------- the model
def test_map_model_declines():
    pred, _ = _declined_prediction()
    assert pred.decline_reason == DECLINE_REASON == "map_market_no_model"
    assert pred.ai_should_skip is True
    assert pred.confidence == 0.0
    assert pred.confidence_components["overall"] == 0.0


# ------------------------------------------------------- niche routing
def test_niche_routes_kxcs2map_to_decline(memory):
    niche = Cs2Niche(GlobalConfig())
    niche.memory = memory
    # No match_type in metadata: would default to match_winner, but the
    # KXCS2MAP id forces the declining map model — even with no match feed.
    market = Market(market_id="KXCS2MAP-1", venue="paper",
                    title="Will Vitality win map 1?", raw={"metadata": {}})
    pred = niche.predict(market)
    assert pred is not None
    assert pred.decline_reason == "map_market_no_model"
    assert pred.ai_should_skip is True


def test_niche_routes_explicit_map_winner_type(memory):
    niche = Cs2Niche(GlobalConfig())
    niche.memory = memory
    market = Market(market_id="OTHER-99", venue="paper",
                    title="map winner", raw={"metadata": {"match_type":
                                                          "map_winner"}})
    pred = niche.predict(market)
    assert pred is not None
    assert pred.decline_reason == "map_market_no_model"


# ------------------------------------------------------- AI orchestrator
def test_ai_orchestrator_skips_declined_prediction(config):
    config.ai_enabled = True   # even enabled, a declined prediction is skipped
    orch = AIOrchestrator(config)
    pred, market = _declined_prediction()
    out = orch.orchestrate(pred, market, niche=None, mode="researcher")
    assert out is pred                     # passed through unchanged
    assert out.ai_adjustment is None       # the LLM never ran


# ------------------------------------------------------- edge engine
def test_edge_engine_refuses_declined_market(config):
    edge = EdgeEngine(config)
    pred, market = _declined_prediction()
    decision = edge.evaluate(pred, market, bankroll=1000.0)
    assert not decision.accepted
    assert decision.reject_reason == "declined_map_market_no_model"
    assert decision.detail.get("decline_reason") == "map_market_no_model"


def test_edge_decline_takes_precedence_over_no_quotes(config):
    """A declined market with NO orderbook must report the decline reason, not
    the misleading 'no_quotes'."""
    edge = EdgeEngine(config)
    pred, _ = _declined_prediction()
    market = Market(market_id="KXCS2MAP-IEM", venue="paper",
                    title="Will NaVi win map 2?")  # no bid/ask
    decision = edge.evaluate(pred, market, bankroll=1000.0)
    assert not decision.accepted
    assert decision.reject_reason == "declined_map_market_no_model"
