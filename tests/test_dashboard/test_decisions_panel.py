"""Sprint 10 §A/§C3: the prediction-detail Decisions panel and Searches panel,
and the niche Settled tab's resolved-decisions table."""


def test_decisions_panel_renders_on_detail(client):
    r = client.get("/predictions/KXC-1")
    assert r.status_code == 200
    assert "Decisions (1)" in r.text
    # The committed call (YES @ 0.46) is shown.
    assert "YES" in r.text


def test_resolved_decision_shows_correctness_badge(client):
    """The settled market's decision shows its outcome correctness."""
    r = client.get("/predictions/KXC-2")
    assert r.status_code == 200
    assert "Decisions (1)" in r.text
    # YES @ 0.62 with outcome YES → correct (✅) with a brier contribution.
    assert "✅" in r.text
    assert "brier" in r.text.lower()


def test_searches_panel_lists_calls(client):
    r = client.get("/predictions/KXC-1")
    assert "Searches (2)" in r.text
    assert "Titled Tuesday Carlsen 2026" in r.text
    assert "event_registration" in r.text
    # One fresh + one cached call were recorded.
    assert "cache" in r.text and "fresh" in r.text


def test_searches_panel_empty_state(client):
    """A market with no recorded searches renders the 'no searches' note rather
    than an empty table."""
    r = client.get("/predictions/KXC-2")
    assert "No external searches needed" in r.text


def test_settled_tab_shows_resolved_decisions(client):
    r = client.get("/api/niche/chess/tab/settled")
    assert r.status_code == 200
    assert "Resolved decisions" in r.text
    # The resolved decision row links to the market.
    assert "KXC-2" in r.text
