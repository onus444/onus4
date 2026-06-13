"""Niche page tabs render; the table is sortable (data attributes present)."""


def test_niche_page_renders_tabs(client):
    r = client.get("/niche/chess")
    assert r.status_code == 200
    assert "Followed" in r.text and "Watching" in r.text and "Settled" in r.text
    assert "KXC-1" in r.text                       # the followed market row
    # Calibration summary line for the niche.
    assert "settled" in r.text.lower()


def test_niche_table_is_sortable(client):
    r = client.get("/niche/chess")
    # Sortable headers carry the data-sortable hook the client JS binds to.
    assert "data-sortable" in r.text
    assert 'data-key="volume"' in r.text


def test_niche_tab_partials(client):
    watching = client.get("/api/niche/chess/tab/watching")
    assert watching.status_code == 200 and "KXC-1" in watching.text
    settled = client.get("/api/niche/chess/tab/settled")
    assert settled.status_code == 200 and "KXC-2" in settled.text
    # Followed tab = the followed subset.
    followed = client.get("/api/niche/chess/tab/followed")
    assert "KXC-1" in followed.text


def test_unknown_niche_empty_state(client):
    r = client.get("/niche/lacrosse")
    assert r.status_code == 200
    assert "No" in r.text                           # intentional empty state
