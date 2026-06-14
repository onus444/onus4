"""Bootstrap runs in a background thread, doesn't block startup, and
auto-resumes from cached state on subsequent runs (Sprint 8 non-blocking fix).

These are sensors for three behaviors:
  - the launcher is non-blocking (the scan loop must start immediately),
  - a failing bootstrap can't take down its siblings or the orchestrator,
  - bootstrap_player_handles is auto-resume safe: it fetches only what's
    missing, negative-caches dead handles, and never repeats work — so the
    8,566 already-cached handles survive a restart untouched.
"""

import os
import tempfile
import threading
import time

import pytest


@pytest.fixture
def orch(config):
    from core.orchestrator import Orchestrator
    d = tempfile.mkdtemp()
    config.ledger_path = os.path.join(d, "l.sqlite")
    config.memory_path = os.path.join(d, "m.sqlite")
    config.kill_switch_file = os.path.join(d, ".k")
    config.ai_enabled = False
    config.discord_enabled = False
    return Orchestrator(config)


# --------------------------------------------------------------- launcher
def test_start_background_bootstraps_does_not_block(orch):
    """The launcher returns immediately while a slow bootstrap keeps running —
    this is what lets the scheduler enter its scan loop without waiting hours."""
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class SlowNiche:
        name = "slow"

        def bootstrap_slow(self):
            started.set()
            release.wait(timeout=5)
            finished.set()
            return {"status": "complete"}

    orch.niches = {"slow": SlowNiche()}

    t0 = time.time()
    orch._start_background_bootstraps()
    elapsed = time.time() - t0

    assert elapsed < 1.0                       # did not block on the bootstrap
    assert started.wait(timeout=2)             # bootstrap is actually running
    assert not finished.is_set()               # ...but hasn't finished yet

    release.set()                              # let the daemon thread complete
    assert finished.wait(timeout=5)


def test_one_bootstrap_raising_does_not_kill_others(orch):
    """A bootstrap that raises is logged and contained; sibling bootstraps and
    the orchestrator carry on."""
    ok_ran = threading.Event()

    class MixedNiche:
        name = "mixed"

        def bootstrap_boom(self):
            raise RuntimeError("boom")

        def bootstrap_ok(self):
            ok_ran.set()
            return {"status": "complete"}

    orch.niches = {"mixed": MixedNiche()}
    orch._start_background_bootstraps()

    assert ok_ran.wait(timeout=5)              # sibling ran despite the boom
    for t in orch._bootstrap_threads:
        t.join(timeout=5)
    assert all(not t.is_alive() for t in orch._bootstrap_threads)


# -------------------------------------------------------------- auto-resume
def test_bootstrap_resumes_without_refetching_cached(orch, monkeypatch):
    """Called twice in a row, the second sweep fetches nothing — the work is
    bounded by what's missing, not by the directory total."""
    niche = orch.niches["chess"]
    handles = [f"gm{i}" for i in range(5)]
    monkeypatch.setattr(niche, "_discover_all_titled_handles",
                        lambda: list(handles))
    fetched: list[str] = []

    def fake_stats(handle):
        fetched.append(handle)
        return [{"time_control": "blitz", "rating": 2700}]

    monkeypatch.setattr(niche, "_fetch_handle_stats", fake_stats)

    r1 = niche.bootstrap_player_handles()
    assert r1["status"] == "complete"
    assert r1["added"] == 5
    assert sorted(fetched) == sorted(handles)

    r2 = niche.bootstrap_player_handles()
    assert r2["status"] == "complete"
    assert r2["added"] == 0
    assert len(fetched) == 5                   # no cached handle re-fetched


def test_all_cached_marks_capability_and_skips_fetch(orch, monkeypatch):
    """When every exposed handle is already cached, the sweep does no network
    work and completion brings the capability online (re-eval + embed)."""
    niche = orch.niches["chess"]
    handles = [f"gm{i}" for i in range(3)]
    for h in handles:
        orch.memory.upsert_player_handle(
            h, [{"time_control": "blitz", "rating": 2600}])

    monkeypatch.setattr(niche, "_discover_all_titled_handles",
                        lambda: list(handles))
    fetched: list[str] = []
    monkeypatch.setattr(niche, "_fetch_handle_stats",
                        lambda h: fetched.append(h) or [])
    monkeypatch.setattr(orch, "_repredict_followed", lambda n: None)
    monkeypatch.setattr(orch.reporter, "capability_online",
                        lambda *a, **k: None)

    result = niche.bootstrap_player_handles()
    assert result["status"] == "complete"
    assert fetched == []                       # exits quickly, no fetches

    assert not orch.memory.has_capability("chess_player_resolver", "chess")
    orch._on_bootstrap_complete("chess", result)
    assert orch.memory.has_capability("chess_player_resolver", "chess")


def test_failed_handle_is_negative_cached_and_skipped(orch, monkeypatch):
    """A handle whose fetch raises is negative-cached and not retried on the
    next sweep."""
    niche = orch.niches["chess"]
    handles = ["good", "dead"]
    monkeypatch.setattr(niche, "_discover_all_titled_handles",
                        lambda: list(handles))
    calls: list[str] = []

    def fake_stats(handle):
        calls.append(handle)
        if handle == "dead":
            raise RuntimeError("404 not found")
        return [{"time_control": "blitz", "rating": 2500}]

    monkeypatch.setattr(niche, "_fetch_handle_stats", fake_stats)

    r1 = niche.bootstrap_player_handles()
    assert r1["added"] == 1
    assert r1["failed"] == 1
    assert "dead" in orch.memory.list_attempted_player_handles()

    r2 = niche.bootstrap_player_handles()
    assert r2["added"] == 0
    assert calls == ["good", "dead"]           # 'dead' not retried
