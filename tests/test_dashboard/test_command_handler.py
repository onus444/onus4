"""Orchestrator-side command handling: validation, application, and the poller's
applied/rejected/failed bookkeeping."""

import pytest

from core.dashboard_commands import (DashboardCommandError,
                                     apply_dashboard_command)
from dashboard.data import commands as cmd


def test_toggle_niche_disable_enable(orch):
    apply_dashboard_command(orch, "toggle_niche",
                            {"niche": "chess", "enabled": False})
    assert "chess" in orch._disabled_niches
    apply_dashboard_command(orch, "toggle_niche",
                            {"niche": "chess", "enabled": True})
    assert "chess" not in orch._disabled_niches


def test_toggle_unknown_niche_raises(orch):
    with pytest.raises(DashboardCommandError):
        apply_dashboard_command(orch, "toggle_niche", {"niche": "go"})


def test_set_llm_budget_applies_immediately(orch):
    msg = apply_dashboard_command(orch, "set_llm_daily_budget", {"usd": 5.5})
    assert orch.config.llm_daily_budget_usd == 5.5
    assert "5.50" in msg


def test_set_llm_budget_validates(orch):
    with pytest.raises(DashboardCommandError):
        apply_dashboard_command(orch, "set_llm_daily_budget", {"usd": "abc"})
    with pytest.raises(DashboardCommandError):
        apply_dashboard_command(orch, "set_llm_daily_budget", {})


def test_pause_resume_and_breaker(orch):
    apply_dashboard_command(orch, "pause_orchestrator", {})
    assert orch._paused is True
    apply_dashboard_command(orch, "resume_orchestrator", {})
    assert orch._paused is False
    apply_dashboard_command(orch, "reset_circuit_breaker", {})  # no raise


def test_run_audit_now_triggers_and_suppresses_nightly(orch, monkeypatch):
    import threading

    ran = threading.Event()
    monkeypatch.setattr(orch, "_run_audit", ran.set)
    orch._last_audit_date = None

    msg = apply_dashboard_command(orch, "run_audit_now", {})
    assert "audit" in msg.lower()
    # The date is stamped synchronously so tonight's automatic run is suppressed.
    assert orch._last_audit_date is not None
    # The audit itself runs off-thread.
    assert ran.wait(timeout=2.0)


def test_run_audit_now_is_a_known_command(orch):
    from core.dashboard_commands import COMMAND_HANDLERS
    assert "run_audit_now" in COMMAND_HANDLERS


def test_reevaluate_unknown_market_raises(orch):
    with pytest.raises(DashboardCommandError):
        apply_dashboard_command(orch, "reevaluate_market",
                                {"market_id": "DOES-NOT-EXIST"})


def test_unknown_command_type_raises(orch):
    with pytest.raises(DashboardCommandError):
        apply_dashboard_command(orch, "rm_rf", {})


# --------------------------------------------------- the poller's bookkeeping
def test_poller_marks_applied(orch):
    cmd.submit_command(orch.config.memory_path, "pause_orchestrator", {})
    orch._poll_dashboard_commands()
    assert orch._paused is True
    recent = cmd.get_recent_commands(orch.config.memory_path)
    applied = next(r for r in recent if r["command_type"] == "pause_orchestrator")
    assert applied["status"] == "applied"
    assert applied["result_message"]


def test_poller_marks_rejected_for_bad_params(orch):
    cmd.submit_command(orch.config.memory_path, "toggle_niche",
                       {"niche": "nonexistent"})
    orch._poll_dashboard_commands()
    rec = cmd.get_recent_commands(orch.config.memory_path)[0]
    assert rec["status"] == "rejected"
    assert "unknown niche" in rec["result_message"].lower()


def test_poller_marks_failed_on_handler_exception(orch, monkeypatch):
    # A non-validation error inside a handler → 'failed', loop survives.
    def boom():
        raise RuntimeError("guardian exploded")
    monkeypatch.setattr(orch.guardian, "reset_breaker", boom)
    cmd.submit_command(orch.config.memory_path, "reset_circuit_breaker", {})
    orch._poll_dashboard_commands()              # must not raise
    rec = cmd.get_recent_commands(orch.config.memory_path)[0]
    assert rec["status"] == "failed"
    assert "guardian exploded" in rec["result_message"]


def test_poller_writes_liveness_snapshot(orch):
    orch._poll_dashboard_commands()
    snap = orch.memory.get_system_state("dashboard_pulse")
    assert snap is not None
    assert "pulse_at" in snap and "mode" in snap and "paused" in snap
