"""Two-sided game coherence: the AI researches an event ONCE and mirrors the
adjustment onto the complementary sibling market (1 - p), instead of researching
each ticker independently and producing divergent, incoherent probabilities."""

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


class _FakeMLBNiche:
    """Minimal duck-typed niche: only what the orchestrator touches for the
    coherence path (name, prompt, no extra tools, the coherence group)."""

    name = "mlb"

    @property
    def researcher_system_prompt(self):
        return "MLB researcher (test)."

    def research_tools(self):
        return {}

    def coherence_group(self, market):
        base, sep, _suffix = str(market.market_id).rpartition("-")
        return base if sep else None


def _market(team):
    return Market(market_id=f"KXMLBGAME-26JUN181410CLEMIL-{team}", venue="paper",
                  title="Cleveland vs Milwaukee", yes_bid=0.48, yes_ask=0.52,
                  raw={"metadata": {"team_a": team}})


def _prediction(team, p):
    return Prediction(niche="mlb", market_id=f"KXMLBGAME-26JUN181410CLEMIL-{team}",
                      venue="paper", quant_prob=p,
                      model_name="mlb_match_winner_v2",
                      confidence_components={"feature_completeness": 0.6})


_DECISION = {
    "adjusted_probability": 0.64, "veto": False, "confidence": 0.7,
    "rationale": "MIL ace edge", "reasoning_human": "edge", "evidence_used": [],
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


def test_sibling_side_mirrors_research_without_new_llm_call(orch):
    niche = _FakeMLBNiche()
    orch._client = FakeClient(_DECISION)

    # First side researched normally (one LLM round + the forced decision round).
    a = orch.orchestrate(_prediction("MIL", 0.60), _market("MIL"), niche=niche,
                         mode="researcher")
    calls_after_a = orch._client.calls
    assert calls_after_a > 0
    assert a.ai_adjustment.applied_prob == pytest.approx(0.64)

    # The complementary side mirrors it (1 - 0.64) with NO new LLM call.
    b = orch.orchestrate(_prediction("CLE", 0.40), _market("CLE"), niche=niche,
                         mode="researcher")
    assert orch._client.calls == calls_after_a            # no new research
    assert b.ai_adjustment.applied_prob == pytest.approx(0.36)
    assert b.ai_adjustment.requested_prob == pytest.approx(0.36)
    assert "[mirrored from game sibling]" in b.ai_adjustment.rationale
    # Coherent: the two final probs sum to ~1.0.
    assert a.final_prob + b.final_prob == pytest.approx(1.0)


def test_coherence_disabled_researches_each_side(orch):
    orch.config.ai_game_coherence_enabled = False
    niche = _FakeMLBNiche()
    orch._client = FakeClient(_DECISION)

    orch.orchestrate(_prediction("MIL", 0.60), _market("MIL"), niche=niche,
                     mode="researcher")
    calls = orch._client.calls
    # With the share disabled, the other side researches independently.
    orch.orchestrate(_prediction("CLE", 0.40), _market("CLE"), niche=niche,
                     mode="researcher")
    assert orch._client.calls > calls
