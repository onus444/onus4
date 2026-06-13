"""Sprint 7 §8: AI research cache. Identical inputs serve from cache (no LLM
call); materially-changed inputs invalidate and re-research."""

import pytest

from engine.ai_orchestrator import AIOrchestrator
from engine.prediction import Prediction
from store.market_memory import MarketMemory
from venues.base import Market


class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Resp:
    def __init__(self, content, stop_reason):
        self.content = content
        self.stop_reason = stop_reason


class FakeClient:
    def __init__(self, decision):
        self.decision = decision
        self.calls = 0

        class _Messages:
            def __init__(self, outer):
                self.outer = outer

            def create(self, **kw):
                self.outer.calls += 1
                if kw.get("tool_choice"):
                    return _Resp([_Block(type="tool_use", name="record_decision",
                                         id="d", input=self.outer.decision)],
                                 "tool_use")
                return _Resp([_Block(type="text", text="analysis")], "end_turn")

        self.messages = _Messages(self)


def _market():
    return Market(market_id="KXCHESSTT-1", venue="paper",
                  title="Carlsen vs Firouzja", yes_bid=0.48, yes_ask=0.52,
                  raw={"metadata": {"player_a": "Carlsen"}})


def _prediction(p=0.60, feat=0.75):
    return Prediction(niche="chess", market_id="KXCHESSTT-1", venue="paper",
                      quant_prob=p, model_name="chess_glicko_logistic_v1",
                      confidence_components={"feature_completeness": feat})


_DECISION = {
    "adjusted_probability": 0.64, "veto": False, "confidence": 0.7,
    "rationale": "form", "reasoning_human": "hot", "evidence_used": ["x"],
    "data_wishlist": [], "human_action_required": False,
    "human_action_description": ""}


@pytest.fixture
def orch(config):
    config.ai_enabled = True
    config.ai_web_search_enabled = False
    o = AIOrchestrator(config)
    o.memory = MarketMemory(":memory:")
    yield o
    o.memory.close()


def test_identical_inputs_hit_cache(orch):
    orch._client = FakeClient(_DECISION)
    out1 = orch.orchestrate(_prediction(), _market(), mode="researcher")
    calls_after_first = orch._client.calls
    assert calls_after_first > 0
    assert out1.ai_adjustment.applied_prob == pytest.approx(0.64)

    # Same inputs → served from cache, no new LLM calls.
    out2 = orch.orchestrate(_prediction(), _market(), mode="researcher")
    assert orch._client.calls == calls_after_first
    assert out2.ai_adjustment.applied_prob == pytest.approx(0.64)
    assert out2.ai_adjustment.reasoning_human == "hot"


def test_changed_quant_prob_invalidates(orch):
    orch._client = FakeClient(_DECISION)
    orch.orchestrate(_prediction(0.60), _market(), mode="researcher")
    calls = orch._client.calls
    # A materially different quant prob is a new cache key → re-research.
    orch.orchestrate(_prediction(0.71), _market(), mode="researcher")
    assert orch._client.calls > calls


def test_changed_feature_completeness_invalidates(orch):
    orch._client = FakeClient(_DECISION)
    orch.orchestrate(_prediction(0.60, feat=0.75), _market(), mode="researcher")
    calls = orch._client.calls
    # New data arrived (feature completeness jumped) → re-research.
    orch.orchestrate(_prediction(0.60, feat=1.0), _market(), mode="researcher")
    assert orch._client.calls > calls


def test_cache_serves_even_when_budget_exhausted(orch):
    orch._client = FakeClient(_DECISION)
    orch.orchestrate(_prediction(), _market(), mode="researcher")
    calls = orch._client.calls

    # Simulate the budget being reached: a cached hit must still serve.
    class _Budget:
        def can_spend(self):
            return False
    orch.budget = _Budget()
    out = orch.orchestrate(_prediction(), _market(), mode="researcher")
    assert orch._client.calls == calls                  # no new LLM call
    assert out.ai_adjustment.applied_prob == pytest.approx(0.64)
