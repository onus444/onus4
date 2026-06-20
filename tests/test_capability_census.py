"""Sprint 11 Part A step 1: capability census + delta detection, and the
Anthropic credit probe degrading gracefully on a 400 'credit balance too low'.
"""

import pytest

from config.global_config import GlobalConfig
from core.orchestrator import Orchestrator
from core.startup_ritual import compute_capability_deltas


def test_deltas_detect_added_and_removed():
    last = {"data_sources": ["chesscom", "lichess"], "niches": ["chess"],
            "web_search_enabled": True}
    current = {"data_sources": ["chesscom", "pandascore"],
               "niches": ["chess", "cs2"], "web_search_enabled": False}
    deltas = compute_capability_deltas(current, last)
    assert "data_sources: pandascore" in deltas.added
    assert "niches: cs2" in deltas.added
    assert "data_sources: lichess" in deltas.removed
    # A scalar flip shows as a removed-old / added-new pair.
    assert "web_search_enabled: True" in deltas.removed
    assert "web_search_enabled: False" in deltas.added


def test_first_run_has_no_deltas():
    deltas = compute_capability_deltas({"niches": ["chess"]}, None)
    assert deltas.added == []
    assert deltas.removed == []


def test_volatile_fields_are_not_deltas():
    """Credit status / lock acquisition flip every run; they must not pollute
    the capability delta list."""
    last = {"anthropic_credits_available": {"status": "ok"},
            "process_lock_acquired": True, "niches": ["chess"]}
    current = {"anthropic_credits_available": {"status": "exhausted"},
               "process_lock_acquired": True, "niches": ["chess"]}
    deltas = compute_capability_deltas(current, last)
    assert deltas.added == []
    assert deltas.removed == []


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


def test_credit_check_disabled_when_ai_off(orch):
    status = orch._check_anthropic_credits()
    assert status["status"] == "disabled"
    assert status["available"] is None


def test_credit_check_handles_400_credit_error(orch, monkeypatch):
    orch.config.ai_enabled = True

    class _Client:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError(
                    "Error code: 400 - your credit balance is too low")

    import sys
    import types
    fake = types.ModuleType("anthropic")
    fake.Anthropic = lambda *a, **k: _Client()
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    status = orch._check_anthropic_credits()
    assert status["status"] == "exhausted"
    assert status["available"] is False


def test_credit_check_other_error_is_unknown(orch, monkeypatch):
    orch.config.ai_enabled = True

    class _Client:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("network unreachable")

    import sys
    import types
    fake = types.ModuleType("anthropic")
    fake.Anthropic = lambda *a, **k: _Client()
    monkeypatch.setitem(sys.modules, "anthropic", fake)

    status = orch._check_anthropic_credits()
    assert status["status"] == "error"
    assert status["available"] is None


def test_census_inventories_capabilities(orch):
    census = orch._startup_capability_census()
    assert set(census["niches"]) == {"chess", "cs2", "mlb"}
    assert "models_by_niche" in census
    assert census["mode"] == "PAPER"
    assert census["anthropic_credits_available"]["status"] == "disabled"
