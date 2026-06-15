"""Sprint 11 Part A step 2: data-source health probing. Each registered source
reports healthy/degraded/failed; a probe that raises is contained, never
crashing the startup sequence."""

import pytest

from config.global_config import GlobalConfig
from core.orchestrator import Orchestrator
from data_sources.base import SourceHealth


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    cfg = GlobalConfig()
    cfg.ledger_path = str(tmp_path / "led.sqlite")
    cfg.memory_path = str(tmp_path / "mem.sqlite")
    cfg.kill_switch_file = str(tmp_path / ".k")
    cfg.ai_enabled = False
    cfg.discord_enabled = False
    return Orchestrator(cfg)


def test_health_check_reports_every_source(orch, monkeypatch):
    # Stub every source's health_check to a fast, deterministic healthy result.
    for source in orch.data_sources_loaded():
        monkeypatch.setattr(source, "health_check",
                            lambda s=source: SourceHealth(s.name, True, 12.3))
    results = orch._startup_data_source_health()
    assert results, "expected at least one data source"
    assert all(r["status"] == "healthy" for r in results.values())
    assert all("latency_ms" in r for r in results.values())


def test_degraded_source_reported(orch, monkeypatch):
    sources = orch.data_sources_loaded()
    monkeypatch.setattr(sources[0], "health_check",
                        lambda: SourceHealth(sources[0].name, False, 9.0,
                                             detail="empty payload"))
    for s in sources[1:]:
        monkeypatch.setattr(s, "health_check",
                            lambda s=s: SourceHealth(s.name, True, 5.0))
    results = orch._startup_data_source_health()
    assert results[sources[0].name]["status"] == "degraded"


def test_failed_probe_does_not_crash(orch, monkeypatch):
    sources = orch.data_sources_loaded()

    def boom():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(sources[0], "health_check", boom)
    for s in sources[1:]:
        monkeypatch.setattr(s, "health_check",
                            lambda s=s: SourceHealth(s.name, True, 5.0))
    results = orch._startup_data_source_health()    # must not raise
    assert results[sources[0].name]["status"] == "failed"
    assert "error" in results[sources[0].name]
