"""Fixtures + fakes for the audit subsystem tests.

Seeds real memory + ledger SQLite files with predictions (quant baseline, AI
adjustment, optional settlement) so the sampler/heuristics/auditor exercise the
real read paths. A tiny fake Anthropic client lets the auditor test run with no
network and assert exactly what context it sent and what tool calls it parsed.
"""

from __future__ import annotations

import time

import pytest

from config.global_config import GlobalConfig
from discovery.market_discovery import DiscoveredMarket
from engine.prediction import AIAdjustment, Prediction
from store.ledger import Ledger
from store.market_memory import MarketMemory


# ----------------------------------------------------------------- seeding
def seed_prediction(mem: MarketMemory, led: Ledger, market_id: str,
                    niche: str = "chess", quant: float = 0.4,
                    final: float | None = None, confidence: float = 0.3,
                    ai_rationale: str = "", subject: str = "Carlsen",
                    market_type: str = "tournament_winner",
                    features: dict | None = None,
                    settled: bool = False, outcome_yes: bool = True,
                    created_at: float | None = None) -> None:
    final = quant if final is None else final
    created_at = created_at if created_at is not None else time.time()
    subj_key = "player_a" if niche == "chess" else "team_a"
    meta = {subj_key: subject, "market_type": market_type}
    mem.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="S",
        title=f"{subject} market {market_id}", niche=niche,
        closes_at="2026-07-01T00:00:00Z", yes_bid=0.48, yes_ask=0.52,
        volume=1000, metadata=meta))
    mem.record_prediction(market_id, niche, {
        "model_prob": quant, "ai_adjusted_prob": final, "implied_prob": 0.5,
        "net_edge": -0.01, "decision": "PASS", "pass_reason": "no edge"})

    pred = Prediction(
        niche=niche, market_id=market_id, venue="paper", quant_prob=quant,
        model_name=f"{niche}_{market_type}_v2", final_prob=final,
        confidence=confidence, features=(features if features is not None
                                         else {"rating": 2800}),
        rationale="quant baseline", created_at=created_at)
    pred.ai_adjustment = AIAdjustment(
        requested_prob=final, applied_prob=final, vetoed=False,
        rationale=ai_rationale, confidence=confidence, model="claude-opus-4-8")
    led.record_prediction(pred)

    if settled:
        mem.settle_market(market_id, outcome_yes)
        led.record_outcome(market_id, "paper", outcome_yes)
        mem.record_outcome_for_calibration(
            market_id=market_id, niche=niche,
            model_name=f"{niche}_{market_type}_v2", market_type=market_type,
            predicted_prob=quant, ai_adjusted_prob=final,
            outcome_yes=outcome_yes, subjects=[subject])


@pytest.fixture
def mem(tmp_path):
    m = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield m
    m.close()


@pytest.fixture
def led(tmp_path):
    l = Ledger(str(tmp_path / "led.sqlite"))
    yield l
    l.close()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    c = GlobalConfig()
    c.ai_enabled = False
    c.web_search_enabled = False
    return c


# ----------------------------------------------------------- fake anthropic
class FakeBlock:
    def __init__(self, type_, name=None, input_=None, id_=None, text=""):
        self.type = type_
        self.name = name
        self.input = input_
        self.id = id_
        self.text = text


class FakeResponse:
    def __init__(self, content, stop_reason):
        self.content = content
        self.stop_reason = stop_reason


class FakeMessages:
    def __init__(self, responses, recorder):
        self._responses = list(responses)
        self._recorder = recorder

    def create(self, **kwargs):
        self._recorder.append(kwargs)
        if self._responses:
            return self._responses.pop(0)
        return FakeResponse([FakeBlock("text", text="done")], "end_turn")


class FakeClient:
    """Returns a scripted sequence of responses; records every create() call so
    tests can assert what context the auditor sent."""

    def __init__(self, responses):
        self.calls: list[dict] = []
        self.messages = FakeMessages(responses, self.calls)


def tool_use(name, input_, id_="t1"):
    return FakeBlock("tool_use", name=name, input_=input_, id_=id_)
