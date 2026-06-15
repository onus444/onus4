"""Sprint 13 — the Control panel's niche toggle: the command queues, the
orchestrator applies it, the state persists, and the page renders it."""

from dashboard.data import commands as cmd
from dashboard.data import memory_reader as mem


def _client_for(memory_path, ledger_path):
    from starlette.testclient import TestClient
    from dashboard.app import create_app
    from dashboard.config import DashboardConfig
    return TestClient(create_app(DashboardConfig(memory_path=memory_path,
                                                 ledger_path=ledger_path)))


def test_set_niche_enabled_command_is_allowed_and_queues(orch):
    cid = cmd.submit_command(orch.config.memory_path, "set_niche_enabled",
                             {"niche": "chess", "enabled": False,
                              "reason": "dormant", "notes": "back for majors"})
    assert cid > 0
    pending = orch.memory.get_pending_dashboard_commands()
    assert any(p["command_type"] == "set_niche_enabled" for p in pending)


def test_orchestrator_applies_toggle_and_persists(orch):
    cmd.submit_command(orch.config.memory_path, "set_niche_enabled",
                       {"niche": "chess", "enabled": False, "reason": "dormant"})
    orch._poll_dashboard_commands()
    st = orch.memory.get_niche_status("chess")
    assert st["enabled"] is False
    assert st["disabled_reason"] == "dormant"
    assert "chess" in orch._disabled_niches

    # Re-enable round-trips through the same path.
    cmd.submit_command(orch.config.memory_path, "set_niche_enabled",
                       {"niche": "chess", "enabled": True})
    orch._poll_dashboard_commands()
    assert orch.memory.get_niche_status("chess")["enabled"] is True
    assert "chess" not in orch._disabled_niches


def test_unknown_niche_toggle_rejected(orch):
    cmd.submit_command(orch.config.memory_path, "set_niche_enabled",
                       {"niche": "soccer", "enabled": False})
    orch._poll_dashboard_commands()
    recent = cmd.get_recent_commands(orch.config.memory_path, limit=5)
    rec = next(r for r in recent if r["command_type"] == "set_niche_enabled")
    assert rec["status"] == "rejected"


def test_reader_exposes_niche_statuses(orch):
    statuses = mem.list_niche_statuses(orch.config.memory_path)
    assert statuses["cs2"]["enabled"] is False
    assert statuses["mlb"]["enabled"] is True


def test_control_page_renders_niche_states(orch):
    client = _client_for(orch.config.memory_path, orch.config.ledger_path)
    resp = client.get("/control")
    assert resp.status_code == 200
    body = resp.text
    assert "Niches" in body
    # cs2 disabled by default → its disable reason is available on the page.
    assert "disabled" in body
    assert "set_niche_enabled" in body
