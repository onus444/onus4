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


def test_set_phase_is_niche_agnostic(orch):
    # The helper takes whatever label/detail it's handed — it must not special-
    # case any niche. Two arbitrary phases round-trip identically.
    for label in ("scanning", "auditing", "settling", "made_up_phase"):
        orch._set_phase(label, {"x": 1})
        assert orch.memory.get_orchestrator_state()["phase"] == label
