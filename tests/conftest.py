import sys
from pathlib import Path

import pytest

# Make the repo root importable when pytest is run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.global_config import GlobalConfig  # noqa: E402
from store.ledger import Ledger  # noqa: E402


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    cfg = GlobalConfig()
    cfg.ledger_path = str(tmp_path / "ledger.sqlite")
    cfg.kill_switch_file = str(tmp_path / ".kill_switch")
    cfg.ai_enabled = False
    # The production default profile is MLB-only (chess/cs2 are implemented but
    # off). The test suite exercises niche-agnostic orchestrator behavior using
    # all three niches, so the shared fixture opts into the full roster; tests
    # that specifically assert the shipped default read GlobalConfig() directly.
    cfg.enabled_niches = ["chess", "cs2", "mlb"]
    cfg.enable_chess = True
    return cfg


@pytest.fixture
def ledger(config):
    led = Ledger(config.ledger_path)
    yield led
    led.close()
