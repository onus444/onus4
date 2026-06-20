"""Structured AI reasoning (summary + key_points + quant_flags) replaces the
free-prose paragraph end-to-end: the orchestrator parses it, the ledger persists
it, decision_view returns it, the decision committer snapshots it onto the
immutable decision, and the dashboard renders it as bullets with a distinct
'Quant flags' group — falling back to prose for legacy rows that predate the
structured fields."""

import pytest
from starlette.testclient import TestClient

from config.global_config import GlobalConfig
from core.orchestrator import Orchestrator
from dashboard.app import create_app
from dashboard.config import DashboardConfig
from discovery.market_discovery import DiscoveredMarket
from engine.ai_orchestrator import AIOrchestrator
from engine.prediction import AIAdjustment, Prediction
from store.ledger import Ledger
from store.market_memory import MarketMemory


# --------------------------------------------------------------- orchestrator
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


@pytest.fixture
def ai_orch():
    cfg = GlobalConfig()
    cfg.ai_max_abs_adjustment = 0.08
    return AIOrchestrator(cfg)


def _make_prediction(market_id="KX-1"):
    return Prediction(
        niche="chess", market_id=market_id, venue="paper", quant_prob=0.58,
        model_name="chess_match_winner_v1", final_prob=0.64, confidence=0.4,
        confidence_components={"overall": 0.4})


def test_apply_bounds_parses_structured_reasoning(ai_orch):
    adj = ai_orch._apply_bounds(
        {"adjusted_probability": 0.64, "veto": False, "confidence": 0.7,
         "rationale": "blitz streak",
         "summary": "Carlsen underpriced",
         "key_points": ["Hot blitz form (14W-2L)", "Soft opponent pool"],
         "quant_flags": ["Quant used a blind 0.50 prior"],
         "evidence_used": ["Lichess 3247"], "data_wishlist": [],
         "human_action_required": False, "human_action_description": ""},
        _make_prediction(), "model", 1)
    assert adj.summary == "Carlsen underpriced"
    assert adj.key_points == ("Hot blitz form (14W-2L)", "Soft opponent pool")
    assert adj.quant_flags == ("Quant used a blind 0.50 prior",)


def test_apply_bounds_caps_bullet_counts(ai_orch):
    adj = ai_orch._apply_bounds(
        {"adjusted_probability": None, "veto": False, "confidence": 0.5,
         "rationale": "",
         "key_points": [f"point {i}" for i in range(9)],
         "quant_flags": [f"flag {i}" for i in range(9)],
         "evidence_used": [], "data_wishlist": [],
         "human_action_required": False, "human_action_description": ""},
        _make_prediction(), "model", 0)
    assert len(adj.key_points) == 5
    assert len(adj.quant_flags) == 3


# ------------------------------------------------------------------- ledger
def test_ledger_roundtrip_and_decision_view(tmp_path):
    led = Ledger(str(tmp_path / "led.sqlite"))
    pred = _make_prediction("KX-RT")
    pred.ai_adjustment = AIAdjustment(
        requested_prob=0.64, applied_prob=0.64, vetoed=False, rationale="r",
        confidence=0.6, summary="One-liner",
        key_points=("a", "b"), quant_flags=("blind prior",))
    led.record_prediction(pred)
    view = led.decision_view("KX-RT")
    assert view["summary"] == "One-liner"
    assert view["key_points"] == ["a", "b"]
    assert view["quant_flags"] == ["blind prior"]
    led.close()


def test_commit_decision_snapshots_bullets(orch):
    orch.memory.upsert_market(DiscoveredMarket(
        market_id="KX-C", event_ticker="E", series_ticker="KXCHESS",
        title="Carlsen vs Naka", niche="chess",
        metadata={"player_a": "Carlsen", "market_type": "match_winner"}))
    orch.memory.mark_following("KX-C", "chess", "predicted this cycle")
    pred = _make_prediction("KX-C")
    pred.ai_adjustment = AIAdjustment(
        requested_prob=0.64, applied_prob=0.64, vetoed=False, rationale="r",
        confidence=0.6, summary="Carlsen underpriced",
        key_points=("Hot form", "Soft pool"),
        quant_flags=("Quant used a blind 0.50 prior",))
    orch.ledger.record_prediction(pred)
    orch._commit_decisions()
    d = orch.memory.get_decisions_for_market("KX-C")[0]
    assert d["summary"] == "Carlsen underpriced"
    assert d["key_points"] == ["Hot form", "Soft pool"]
    assert d["quant_flags"] == ["Quant used a blind 0.50 prior"]


# --------------------------------------------------------------- dashboard
def _dash(tmp_path):
    mem_path = str(tmp_path / "mem.sqlite")
    led_path = str(tmp_path / "led.sqlite")
    return mem_path, led_path, DashboardConfig(
        memory_path=mem_path, ledger_path=led_path)


def test_dashboard_renders_bullets_and_quant_flags(tmp_path):
    mem_path, led_path, cfg = _dash(tmp_path)
    mem = MarketMemory(mem_path)
    mem.upsert_market(DiscoveredMarket(
        market_id="KXB-1", event_ticker="E", series_ticker="KXCHESS",
        title="Bullet market", niche="chess",
        metadata={"player_a": "A", "market_type": "match_winner"}))
    mem.mark_following("KXB-1", "chess", "seed")
    mem.record_decision(
        market_id="KXB-1", niche="chess", direction="YES", probability=0.66,
        confidence=0.4, summary="Carlsen underpriced",
        key_points=["Hot blitz form here", "Soft opponent pool here"],
        quant_flags=["Quant used a blind 0.50 prior"], origin="startup_ritual")
    mem.close()

    r = TestClient(create_app(cfg)).get("/predictions/KXB-1")
    assert r.status_code == 200
    assert "Carlsen underpriced" in r.text
    assert "Hot blitz form here" in r.text
    assert "Quant flags" in r.text
    assert "Quant used a blind 0.50 prior" in r.text


def test_dashboard_falls_back_to_prose_for_legacy_decision(tmp_path):
    mem_path, led_path, cfg = _dash(tmp_path)
    mem = MarketMemory(mem_path)
    mem.upsert_market(DiscoveredMarket(
        market_id="KXB-2", event_ticker="E", series_ticker="KXCHESS",
        title="Legacy market", niche="chess",
        metadata={"player_a": "A", "market_type": "match_winner"}))
    mem.mark_following("KXB-2", "chess", "seed")
    # No key_points → legacy prose path.
    mem.record_decision(
        market_id="KXB-2", niche="chess", direction="YES", probability=0.66,
        confidence=0.4, ai_reasoning="legacy prose reasoning here",
        origin="startup_ritual")
    mem.close()

    r = TestClient(create_app(cfg)).get("/predictions/KXB-2")
    assert r.status_code == 200
    assert "legacy prose reasoning here" in r.text
    assert "Quant flags" not in r.text
