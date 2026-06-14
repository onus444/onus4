"""/improvements page: renders, filters, status updates persist (as queued
commands), evidence-market links resolve, nav badge appears."""

from __future__ import annotations

from audit.suggestion import Suggestion
from store.market_memory import MarketMemory


def _seed_suggestion(path, severity=5, status="open", title="fix the resolver",
                     niche="chess", markets=("KXC-1",)):
    m = MarketMemory(path)
    s = Suggestion.create("code", severity, title, "a detailed description",
                          evidence_markets=list(markets),
                          suggested_action="edit niches/chess/player_resolver.py",
                          cursor_prompt_draft="Fix the PlayerResolver fallback.",
                          affected_niche=niche,
                          affected_module="niches/chess/player_resolver.py")
    s.first_seen_at = s.last_seen_at = "2026-06-10T00:00:00Z"
    s.status = status
    m.upsert_suggestion(s)
    m.close()
    return s.suggestion_id


def test_improvements_index_renders(client, dbs):
    _seed_suggestion(dbs["memory_path"], title="fix the resolver fallback")
    r = client.get("/improvements")
    assert r.status_code == 200
    assert "Self-improvement queue" in r.text
    assert "fix the resolver fallback" in r.text


def test_nav_badge_shows_for_high_severity(client, dbs):
    _seed_suggestion(dbs["memory_path"], severity=5)
    r = client.get("/")
    assert r.status_code == 200
    # The Improvements nav link carries a numeric badge for sev-4/5 open items.
    assert "nav-badge" in r.text


def test_status_filter_excludes_dismissed_by_default(client, dbs):
    _seed_suggestion(dbs["memory_path"], status="dismissed",
                     title="already dismissed thing")
    # Default status=open should hide it.
    assert "already dismissed thing" not in client.get("/improvements").text
    # status=all surfaces it.
    assert "already dismissed thing" in client.get(
        "/improvements?status=all").text


def test_detail_page_and_evidence_links(client, dbs):
    sid = _seed_suggestion(dbs["memory_path"], markets=("KXC-1", "KXC-2"))
    r = client.get(f"/improvements/{sid}")
    assert r.status_code == 200
    assert "a detailed description" in r.text
    assert "Fix the PlayerResolver fallback." in r.text   # cursor prompt
    # Evidence markets link to their prediction-detail pages.
    assert "/predictions/KXC-1" in r.text
    assert "/predictions/KXC-2" in r.text


def test_status_update_queues_command(client, dbs):
    from dashboard.data import commands as cmd
    sid = _seed_suggestion(dbs["memory_path"])
    r = client.post(f"/api/improvements/{sid}/status",
                    content="status=in_progress",
                    headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    # The triage action persists as a pending command for the orchestrator.
    recent = cmd.get_recent_commands(dbs["memory_path"], limit=5)
    assert any(c["command_type"] == "update_suggestion_status"
               and c["params"].get("suggestion_id") == sid
               and c["params"].get("status") == "in_progress"
               for c in recent)


def test_status_update_rejects_bad_status(client, dbs):
    sid = _seed_suggestion(dbs["memory_path"])
    r = client.post(f"/api/improvements/{sid}/status",
                    content="status=banana",
                    headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    assert "invalid status" in r.text
