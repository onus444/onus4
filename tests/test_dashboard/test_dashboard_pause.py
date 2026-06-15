"""pause_orchestrator actually pauses scan_all; resume_orchestrator unpauses."""

from dashboard.data import commands as cmd


def test_pause_command_pauses_scan_all(orch, monkeypatch):
    # Don't hit the network: count scans without doing real work.
    scanned = []
    monkeypatch.setattr(orch, "_discovery_pass", lambda: {})
    monkeypatch.setattr(orch, "scan_niche", lambda name: scanned.append(name))

    # Baseline: a normal cycle scans the niches.
    orch.scan_all()
    assert scanned                                # scanned at least one niche
    scanned.clear()

    # Queue + apply a pause, then a cycle must skip entirely.
    cmd.submit_command(orch.config.memory_path, "pause_orchestrator", {})
    orch._poll_dashboard_commands()
    assert orch._paused is True
    count_before = orch._scan_count
    orch.scan_all()
    assert scanned == []                          # no niche scanned while paused
    assert orch._scan_count == count_before       # cycle skipped before counting

    # Resume → scanning happens again.
    cmd.submit_command(orch.config.memory_path, "resume_orchestrator", {})
    orch._poll_dashboard_commands()
    assert orch._paused is False
    orch.scan_all()
    assert scanned                                # back to scanning


def test_disabled_niche_skipped_but_others_run(orch, monkeypatch):
    scanned = []
    monkeypatch.setattr(orch, "_discovery_pass", lambda: {})
    monkeypatch.setattr(orch, "scan_niche", lambda name: scanned.append(name))
    cmd.submit_command(orch.config.memory_path, "toggle_niche",
                       {"niche": "chess", "enabled": False})
    orch._poll_dashboard_commands()
    orch.scan_all()
    assert "chess" not in scanned
    # cs2 ships disabled by default (Sprint 13 niche_status seed), so the other
    # niche that keeps scanning is mlb — disabling one niche never stops the rest.
    assert "mlb" in scanned
    assert "cs2" not in scanned
