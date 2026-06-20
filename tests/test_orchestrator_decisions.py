"""Sprint 10 §A: the orchestrator's 6-hourly decision committer end-to-end —
it assembles the prediction view from the ledger + memory, commits a decision on
each followed market, and resolution flows through the manual settle path."""

import pytest

from config.global_config import GlobalConfig
from core.orchestrator import Orchestrator
from discovery.market_discovery import DiscoveredMarket
from engine.prediction import AIAdjustment, Prediction


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    cfg = GlobalConfig()
    cfg.ledger_path = str(tmp_path / "led.sqlite")
    cfg.memory_path = str(tmp_path / "mem.sqlite")
    cfg.kill_switch_file = str(tmp_path / ".k")
    cfg.ai_enabled = False
    cfg.discord_enabled = False
    cfg.enabled_niches = ["chess", "cs2", "mlb"]
    cfg.enable_chess = True
    return Orchestrator(cfg)


def _follow_with_prediction(orch, market_id="KX-1", prob=0.62, conf=0.3):
    orch.memory.upsert_market(DiscoveredMarket(
        market_id=market_id, event_ticker="E", series_ticker="KXCHESS",
        title="Carlsen vs Naka", niche="chess",
        metadata={"player_a": "Carlsen", "market_type": "match_winner"}))
    orch.memory.mark_following(market_id, "chess", "predicted this cycle")
    pred = Prediction(
        niche="chess", market_id=market_id, venue="paper", quant_prob=0.58,
        model_name="chess_match_winner_v1", final_prob=prob, confidence=conf,
        confidence_components={"overall": conf})
    pred.ai_adjustment = AIAdjustment(
        requested_prob=prob, applied_prob=prob, vetoed=False,
        rationale="r", confidence=0.4, reasoning_human="carlsen stronger",
        evidence_used=("blitz 2882",))
    orch.ledger.record_prediction(pred)


def test_commit_decisions_snapshots_followed_markets(orch):
    _follow_with_prediction(orch, "KX-1", prob=0.62, conf=0.3)
    orch._commit_decisions()
    decisions = orch.memory.get_decisions_for_market("KX-1")
    assert len(decisions) == 1
    d = decisions[0]
    assert d["direction"] == "YES"
    assert d["probability"] == 0.62
    assert d["quant_model"] == "chess_match_winner_v1"
    assert d["evidence_used"] == ["blitz 2882"]
    assert d["ai_reasoning"] == "carlsen stronger"


def test_commit_decisions_skips_when_paused(orch):
    _follow_with_prediction(orch, "KX-1")
    orch._paused = True
    orch._commit_decisions()
    assert orch.memory.get_decisions_for_market("KX-1") == []


def test_low_confidence_is_not_snapshotted(orch):
    _follow_with_prediction(orch, "KX-1", conf=0.01)   # below abstain floor
    orch._commit_decisions()
    assert orch.memory.get_decisions_for_market("KX-1") == []


def test_settle_resolves_committed_decisions(orch):
    _follow_with_prediction(orch, "KX-1", prob=0.62, conf=0.3)
    orch._commit_decisions()
    orch.settle_market("KX-1", outcome_yes=True)
    d = orch.memory.get_latest_decision("KX-1")
    assert d["resolved_outcome"] == "YES"
    assert d["correct"] is True
    assert d["brier_contribution"] is not None
