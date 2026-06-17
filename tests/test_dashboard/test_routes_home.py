"""Home page renders with the hero and a niche card per niche."""


def test_home_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "PAPER" in r.text                      # mode badge (no snapshot → default)
    assert "chess" in r.text                      # a niche card
    assert "Recent activity" in r.text


def test_home_hero_partial(client):
    r = client.get("/api/home/hero")
    assert r.status_code == 200
    assert "Bankroll" in r.text and "Guardian" in r.text


def test_home_activity_partial_shows_events(client):
    r = client.get("/api/home/activity")
    assert r.status_code == 200
    # The seeded settlement / guardian reset / bet should surface.
    assert "KXC-2" in r.text or "guardian" in r.text


def test_hero_uses_snapshot_when_present(client, dbs):
    # Write a live snapshot and confirm the hero reflects it.
    from store.market_memory import MarketMemory
    m = MarketMemory(dbs["memory_path"])
    m.set_system_state("dashboard_pulse", {
        "mode": "LIVE", "venue": "kalshi", "cash": 4242.0,
        "guardian": {}, "paused": True, "pulse_at": 9e9})
    m.close()
    r = client.get("/api/home/hero")
    assert "LIVE" in r.text and "PAUSED" in r.text
    assert "4,242" in r.text


def test_hero_shows_startup_phase_progress(client, dbs):
    """During the startup ritual the hero surfaces the live phase + progress
    ('14/25') so a long, healthy wake-up reads as working, not dead."""
    from store.market_memory import MarketMemory
    m = MarketMemory(dbs["memory_path"])
    m.update_orchestrator_phase("startup_ritual",
                                {"step": "definitive decisions",
                                 "done": 14, "total": 25})
    m.close()
    r = client.get("/api/home/hero")
    assert "Phase" in r.text
    assert "14/25" in r.text


def test_hero_renders_startup_progress_bar(client, dbs):
    """During the startup ritual the home page shows the progress banner with a
    determinate bar + 'done/total' label."""
    from store.market_memory import MarketMemory
    m = MarketMemory(dbs["memory_path"])
    m.update_orchestrator_phase("startup_ritual",
                                {"step": "definitive decisions",
                                 "done": 6, "total": 24})
    m.close()
    r = client.get("/api/home/hero")
    assert "startup-banner" in r.text
    assert "startup-progress-fill" in r.text
    assert "width: 25%" in r.text            # 6/24
    assert "6/24 decisions" in r.text


def test_hero_liveness_pulse_drives_alive_dot(client, dbs):
    """A fresh daemon liveness pulse makes the hero pulse green even when no
    dashboard snapshot was ever written by the (busy) work thread."""
    import time as _t
    from store.market_memory import MarketMemory
    m = MarketMemory(dbs["memory_path"])
    m.set_system_state("liveness_pulse", {"pulse_at": _t.time(), "pid": 1})
    m.close()
    r = client.get("/api/home/hero")
    assert "dot-pulse dot-green" in r.text
