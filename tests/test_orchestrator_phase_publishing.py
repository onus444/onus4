"""Orchestrator phase publishing (Sprint 12 §A): scan / audit / settle / decision
transitions are reflected in the orchestrator_state table, and the helper holds
no per-niche knowledge."""

from __future__ import annotations

import pytest

from audit.auditor import AuditCycleResult


@pytest.fixture
def orch(config, tmp_path):
    from core.orchestrator import Orchestrator
    config.ledger_path = str(tmp_path / "ph_ledger.sqlite")
    config.memory_path = str(tmp_path / "ph_memory.sqlite")
    config.kill_switch_file = str(tmp_path / ".k")
    config.ai_enabled = False
    config.discord_enabled = False
    return Orchestrator(config)


def test_set_phase_writes_state(orch):
    orch._set_phase("scanning", {"niche": "chess"})
    st = orch.memory.get_orchestrator_state()
    assert st["phase"] == "scanning"
    assert st["phase_detail"].get("niche") == "chess"


def test_scan_niche_publishes_scanning(orch, monkeypatch):
    monkeypatch.setattr(orch, "_prioritized_markets",
                        lambda name, niche: [])
    orch.scan_niche("chess")
    st = orch.memory.get_orchestrator_state()
    assert st["phase"] == "scanning"
    assert st["phase_detail"].get("niche") == "chess"


def test_scan_all_returns_to_idle(orch, monkeypatch):
    monkeypatch.setattr(orch, "_discovery_pass", lambda: {})
    monkeypatch.setattr(orch, "_prioritized_markets", lambda name, niche: [])
    orch.scan_all()
    assert orch.memory.get_orchestrator_state()["phase"] == "idle"


def test_audit_and_settle_and_decisions_publish_phases(orch, monkeypatch):
    seq: list[str] = []
    original = orch.memory.update_orchestrator_phase

    def record(phase, detail=None):
        seq.append(phase)
        return original(phase, detail)

    monkeypatch.setattr(orch.memory, "update_orchestrator_phase", record)

    monkeypatch.setattr(orch.auditor, "run_audit_cycle",
                        lambda niches: AuditCycleResult())
    orch._run_audit()

    monkeypatch.setattr(orch.settlement_poller, "poll",
                        lambda *a, **k: None)
    orch._settlement_pass()

    orch._commit_decisions()

    assert "auditing" in seq
    assert "settling" in seq
    assert "committing_decisions" in seq
    # Every instrumented pass returns the orchestrator to idle when it finishes.
    assert seq[-1] == "idle"
    assert orch.memory.get_orchestrator_state()["phase"] == "idle"


def test_heartbeat_republishes_current_phase(orch, monkeypatch):
    # The 10s command poll's liveness heartbeat re-publishes whatever phase is
    # current (refreshing last_updated_at) without changing the label — so the
    # /activity "Now" widget can't go stale during the idle gap between scans.
    orch._set_phase("idle", {"interval_seconds": 300})
    seq: list[tuple] = []
    original = orch.memory.update_orchestrator_phase

    def record(phase, detail=None):
        seq.append((phase, detail or {}))
        return original(phase, detail)

    monkeypatch.setattr(orch.memory, "update_orchestrator_phase", record)
    orch._heartbeat()
    assert seq == [("idle", {"interval_seconds": 300})]
    assert orch.memory.get_orchestrator_state()["phase"] == "idle"


def test_poll_dashboard_commands_heartbeats(orch, monkeypatch):
    # The 10s dashboard-command poll must end with a phase heartbeat so liveness
    # stays fresh even when no commands and no scan are running.
    orch._set_phase("idle")
    calls: list[str] = []
    original = orch.memory.update_orchestrator_phase
    monkeypatch.setattr(orch.memory, "update_orchestrator_phase",
                        lambda phase, detail=None: (calls.append(phase),
                                                    original(phase, detail))[1])
    orch._poll_dashboard_commands()
    assert calls and calls[-1] == "idle"


def test_scan_niche_heartbeats_per_market(orch, monkeypatch):
    # Each market in a niche scan re-publishes "scanning" with generic progress
    # detail, so a long cycle keeps refreshing the liveness signal. This is the
    # Kalshi prediction loop, so enable the pipeline (off by default).
    orch.config.kalshi_pipeline_enabled = True
    from venues.base import Market
    markets = [Market(market_id="m1", venue="paper", title="A"),
               Market(market_id="m2", venue="paper", title="B")]
    monkeypatch.setattr(orch, "_prioritized_markets",
                        lambda name, niche: markets)
    # Keep the maker-fill tick offline (no orderbook fetch) — this test is about
    # the per-market heartbeat, not the venue.
    monkeypatch.setattr(orch.venue, "tick", lambda market_id: [])
    # Both quant and the AI standalone abstain → each market is set-phased then
    # skipped, exercising only the per-market heartbeat path.
    monkeypatch.setattr(orch.quant, "predict", lambda niche, market: None)
    monkeypatch.setattr(orch.ai, "orchestrate_standalone",
                        lambda market, niche: None)
    seen: list[tuple] = []
    original = orch.memory.update_orchestrator_phase

    def record(phase, detail=None):
        seen.append((phase, detail or {}))
        return original(phase, detail)

    monkeypatch.setattr(orch.memory, "update_orchestrator_phase", record)
    orch.scan_niche("chess")
    processing = {d.get("processing") for p, d in seen
                  if p == "scanning" and d.get("processing")}
    assert processing == {"m1", "m2"}
    # The progress detail is niche-agnostic and carries a countdown of queued.
    queued = [d["queued"] for p, d in seen
              if p == "scanning" and "queued" in d]
    assert queued == [1, 0]


def test_set_phase_is_niche_agnostic(orch):
    # The helper takes whatever label/detail it's handed — it must not special-
    # case any niche. Two arbitrary phases round-trip identically.
    for label in ("scanning", "auditing", "settling", "made_up_phase"):
        orch._set_phase(label, {"x": 1})
        assert orch.memory.get_orchestrator_state()["phase"] == label
