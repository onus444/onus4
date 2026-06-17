"""Sprint 15 wiring: the orchestrator builds the normalizer registry once and
injects the SAME instance into every niche, and each niche exposes it (plus the
provenance bucket) through its predict context."""

import pytest

from config.global_config import GlobalConfig
from core.orchestrator import Orchestrator

_EXPECTED = {"mlb_stats_api", "chesscom", "lichess", "open_meteo", "espn_api",
             "pybaseball_source", "pandascore", "kalshi_odds", "polymarket_odds"}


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


def test_registry_has_a_normalizer_per_known_source(orch):
    assert _EXPECTED.issubset(set(orch.normalizers))


def test_same_registry_injected_into_every_niche(orch):
    for niche in orch.niches.values():
        assert niche.normalizers is orch.normalizers


def test_build_context_exposes_normalizers_and_bucket(orch):
    for name in ("mlb", "chess"):
        niche = orch.niches.get(name)
        if niche is None:
            continue
        ctx = niche._build_context()
        assert ctx["normalizers"] is orch.normalizers
        assert ctx["data_sources_consulted"] == []
