"""Bulk suggestion management (Sprint 12 §C): a bulk status change applied via
the command handler persists across every selected suggestion, and the index
route queues the bulk command."""

from __future__ import annotations

from audit.suggestion import Suggestion
from core.dashboard_commands import (DashboardCommandError,
                                     apply_dashboard_command)


def _seed(orch, title: str) -> str:
    s = Suggestion.create("code", 3, title, "a description")
    s.first_seen_at = s.last_seen_at = "2026-06-10T00:00:00Z"
    orch.memory.upsert_suggestion(s)
    return s.suggestion_id


def test_bulk_obsolete_with_reason_persists(orch):
    ids = [_seed(orch, f"already-fixed issue {i}") for i in range(4)]
    msg = apply_dashboard_command(orch, "bulk_update_suggestion_status", {
        "suggestion_ids": ids, "status": "obsolete",
        "note": "fixed in sprint 12"})
    assert "4 suggestion(s) marked obsolete" in msg
    for sid in ids:
        s = orch.memory.get_suggestion(sid)
        assert s["status"] == "obsolete"
        assert s["obsoleted_reason"] == "fixed in sprint 12"
        assert s["obsoleted_by"] == "operator"


def test_bulk_applied_records_fixed_in_commit(orch):
    ids = [_seed(orch, f"applied issue {i}") for i in range(3)]
    apply_dashboard_command(orch, "bulk_update_suggestion_status", {
        "suggestion_ids": ids, "status": "applied",
        "fixed_in_commit": "PR #142"})
    for sid in ids:
        s = orch.memory.get_suggestion(sid)
        assert s["status"] == "applied"
        assert s["fixed_in_commit"] == "PR #142"


def test_bulk_skips_unknown_ids(orch):
    real = _seed(orch, "a real one")
    msg = apply_dashboard_command(orch, "bulk_update_suggestion_status", {
        "suggestion_ids": [real, "deadbeef"], "status": "dismissed"})
    assert "1 suggestion(s) marked dismissed" in msg
    assert "1 unknown skipped" in msg
    assert orch.memory.get_suggestion(real)["status"] == "dismissed"


def test_bulk_rejects_bad_status(orch):
    sid = _seed(orch, "yet another")
    try:
        apply_dashboard_command(orch, "bulk_update_suggestion_status",
                                {"suggestion_ids": [sid], "status": "banana"})
        assert False, "expected a DashboardCommandError"
    except DashboardCommandError as exc:
        assert "unknown status" in str(exc)


def test_bulk_route_queues_command(client, dbs):
    from audit.suggestion import Suggestion as S
    from dashboard.data import commands as cmd
    from store.market_memory import MarketMemory

    m = MarketMemory(dbs["memory_path"])
    sids = []
    for i in range(2):
        s = S.create("code", 3, f"bulk row {i}", "d")
        s.first_seen_at = s.last_seen_at = "2026-06-10T00:00:00Z"
        m.upsert_suggestion(s)
        sids.append(s.suggestion_id)
    m.close()

    body = "&".join(f"suggestion_ids={sid}" for sid in sids) \
        + "&status=obsolete&note=done&fixed_in_commit=xyz"
    r = client.post("/api/improvements/bulk", content=body,
                    headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    recent = cmd.get_recent_commands(dbs["memory_path"], limit=5)
    match = [c for c in recent
             if c["command_type"] == "bulk_update_suggestion_status"]
    assert match
    assert set(match[0]["params"].get("suggestion_ids", [])) == set(sids)
    assert match[0]["params"].get("status") == "obsolete"


def test_bulk_route_requires_selection(client, dbs):
    r = client.post("/api/improvements/bulk", content="status=obsolete",
                    headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    assert "no suggestions selected" in r.text


def test_index_page_shows_bulk_controls(client, dbs):
    from store.market_memory import MarketMemory
    from audit.suggestion import Suggestion as S
    m = MarketMemory(dbs["memory_path"])
    s = S.create("code", 5, "a checkbox row", "d")
    s.first_seen_at = s.last_seen_at = "2026-06-10T00:00:00Z"
    m.upsert_suggestion(s)
    m.close()
    r = client.get("/improvements")
    assert 'class="bulk-check"' in r.text
    assert 'id="bulk-toolbar"' in r.text
