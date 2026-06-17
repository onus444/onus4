"""AI researcher mode (Sprint 5 section 3).

The AI runs as a domain-expert researcher only for top-N prioritized markets;
"skip" mode is pure quant-only. The decision comes back through a forced
record_decision tool call (schema enforced), and the veto path works.
"""

import os
import tempfile

import pytest

from engine.ai_orchestrator import AIOrchestrator
from engine.prediction import Prediction
from niches.chess.niche import ChessNiche
from venues.base import Market


# ---------------------------------------------------------- fake client
class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Resp:
    def __init__(self, content, stop_reason):
        self.content = content
        self.stop_reason = stop_reason


class FakeClient:
    """Two-phase: the research turn returns text (no tool), then the forced
    record_decision turn returns the structured decision."""

    def __init__(self, decision):
        self.decision = decision
        self.calls = 0
        self.systems = []

        class _Messages:
            def __init__(self, outer):
                self.outer = outer

            def create(self, **kw):
                self.outer.calls += 1
                self.outer.systems.append(kw.get("system"))
                if kw.get("tool_choice"):           # forced record_decision turn
                    return _Resp([_Block(type="tool_use", name="record_decision",
                                         id="d", input=self.outer.decision)],
                                 "tool_use")
                return _Resp([_Block(type="text", text="analysis")], "end_turn")

        self.messages = _Messages(self)


def _market():
    return Market(market_id="KXCHESSTT-1", venue="paper",
                  title="Carlsen vs Firouzja", yes_bid=0.48, yes_ask=0.52,
                  raw={"metadata": {"player_a": "Carlsen", "player_b": "Firouzja"}})


def _prediction(p=0.60):
    return Prediction(niche="chess", market_id="KXCHESSTT-1", venue="paper",
                      quant_prob=p, model_name="glicko")


@pytest.fixture
def orch(config):
    config.ai_enabled = True
    config.ai_web_search_enabled = False
    o = AIOrchestrator(config)
    return o


# ------------------------------------------------------------- skip mode
def test_skip_mode_makes_no_ai_call(orch):
    orch._client = FakeClient({})
    p = _prediction(0.6)
    out = orch.orchestrate(p, _market(), niche=ChessNiche(orch.config),
                           mode="skip")
    assert out.ai_adjustment is None          # quant stands
    assert out.final_prob == pytest.approx(0.6)
    assert orch._client.calls == 0            # the AI was never invoked


# --------------------------------------------------------- researcher mode
def test_researcher_mode_records_decision(orch):
    orch._client = FakeClient({
        "adjusted_probability": 0.64, "veto": False, "confidence": 0.7,
        "rationale": "recent blitz form", "reasoning_human": "Carlsen is hot.",
        "evidence_used": ["Lichess 3247"], "data_wishlist": [],
        "human_action_required": False, "human_action_description": ""})
    niche = ChessNiche(orch.config)
    out = orch.orchestrate(_prediction(0.60), _market(), niche=niche,
                           mode="researcher")
    assert out.ai_adjustment is not None
    assert out.ai_adjustment.applied_prob == pytest.approx(0.64)
    # The ACTIVE niche's domain-expert prompt was used, not the generic one.
    # The wrapper sends system as cache-tagged content blocks (a list), so pull
    # the text back out before checking.
    def _systxt(s):
        if isinstance(s, list):
            return " ".join(b.get("text", "") for b in s if isinstance(b, dict))
        return s or ""
    assert any("chess analyst" in _systxt(s).lower() for s in orch._client.systems)


def test_researcher_veto_path(orch):
    orch._client = FakeClient({
        "adjusted_probability": None, "veto": True, "confidence": 0.9,
        "rationale": "player withdrew", "reasoning_human": "Withdrawal.",
        "evidence_used": [], "data_wishlist": [],
        "human_action_required": False, "human_action_description": ""})
    out = orch.orchestrate(_prediction(0.60), _market(),
                           niche=ChessNiche(orch.config), mode="researcher")
    assert out.ai_adjustment.vetoed is True


def test_wishlist_item_carries_human_action_flag(orch):
    orch._client = FakeClient({
        "adjusted_probability": None, "veto": False, "confidence": 0.5,
        "rationale": "", "reasoning_human": "", "evidence_used": [],
        "data_wishlist": [{"what": "FIDE blitz API", "why": "time control",
                           "estimated_value": "3%", "how_to_get": "fide.com",
                           "human_action_required": True}],
        "human_action_required": True, "human_action_description": "register"})
    out = orch.orchestrate(_prediction(0.60), _market(),
                           niche=ChessNiche(orch.config), mode="researcher")
    wl = out.ai_adjustment.data_wishlist
    assert wl and wl[0]["human_action_required"] is True


# --------------------------------------------- AI called only for top-N
def test_ai_runs_only_on_top_n_prioritized(config):
    """End-to-end: only the top-N prioritized markets are predicted on (and thus
    handed to the AI); the rest are tracked but not predicted."""
    from core.orchestrator import Orchestrator
    from discovery.market_discovery import DiscoveredMarket

    d = tempfile.mkdtemp()
    config.ledger_path = os.path.join(d, "l.sqlite")
    config.memory_path = os.path.join(d, "m.sqlite")
    config.kill_switch_file = os.path.join(d, ".k")
    config.ai_enabled = False
    config.discord_enabled = False
    config.max_predictions_per_cycle = {"chess": 2}
    config.priority_min_score = 0.0
    orch = Orchestrator(config)

    import time
    closes = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                           time.gmtime(time.time() + 3 * 86400))
    markets = []
    for i in range(5):
        dm = DiscoveredMarket(
            market_id=f"KXCHESSTT-{i}", event_ticker="E",
            series_ticker="KXCHESSTT", title=f"Carlsen vs Rival{i}",
            niche="chess", closes_at=closes, yes_bid=0.48, yes_ask=0.52,
            volume=1000 * (5 - i),     # descending volume → descending priority
            metadata={"player_a": "Carlsen", "player_b": f"Rival{i}"})
        orch.memory.upsert_market(dm)
        markets.append(dm)
    orch._discovered = {"chess": markets}

    picked = orch._prioritized_markets("chess", orch.niches["chess"])
    assert len(picked) == 2                    # only top-N go to prediction
    followed = {m["market_id"] for m in orch.memory.get_followed_markets("chess")}
    # The two predicted markets are followed; the others are tracked, not followed.
    assert len(followed) <= 2
    tracked = orch.memory.get_tracked_markets("chess")
    assert len(tracked) == 3                    # 5 - 2 predicted
