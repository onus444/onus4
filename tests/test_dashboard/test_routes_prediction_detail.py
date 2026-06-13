"""Prediction detail renders all panels; missing data shows empty states."""


def test_detail_renders_all_panels(client):
    r = client.get("/predictions/KXC-1")
    assert r.status_code == 200
    assert "Carlsen wins Titled Tuesday" in r.text   # header
    assert "Probability over time" in r.text         # chart panel
    assert "Fee &amp; edge" in r.text or "Fee" in r.text
    assert "AI reasoning history" in r.text
    assert "Carlsen underpriced" in r.text           # the seeded AI rationale
    assert "Confidence" in r.text


def test_detail_subject_context(client):
    r = client.get("/predictions/KXC-1")
    assert "Subject context" in r.text
    assert "MagnusCarlsen" in r.text                 # cached handle surfaced


def test_settled_market_shows_settlement(client):
    r = client.get("/predictions/KXC-2")
    assert r.status_code == 200
    assert "Settlement" in r.text
    assert "SETTLED" in r.text


def test_missing_market_empty_state(client):
    r = client.get("/predictions/GHOST-1")
    assert r.status_code == 200
    assert "Market not found" in r.text
