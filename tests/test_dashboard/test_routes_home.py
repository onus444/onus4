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
