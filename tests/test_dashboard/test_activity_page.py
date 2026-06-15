"""/activity (Live Activity, Sprint 12 §A): page renders, the current phase
reflects the orchestrator_state table, and the event stream is newest-first."""

from __future__ import annotations

import time

from dashboard.data import activity_reader as act
from store.market_memory import MarketMemory


def test_activity_page_renders(client, dbs):
    r = client.get("/activity")
    assert r.status_code == 200
    assert "Live Activity" in r.text
    # The four sections are present (NOW / PAST 5 MIN / PAST HOUR / 24 HOURS).
    assert "Now" in r.text
    assert "Past 5 minutes" in r.text
    assert "PAST HOUR" in r.text
    assert "PAST 24 HOURS" in r.text


def test_current_phase_reflects_state(client, dbs):
    m = MarketMemory(dbs["memory_path"])
    m.update_orchestrator_phase("scanning", {"niche": "cs2", "queued": 5})
    m.close()

    phase = act.get_current_phase(dbs["memory_path"])
    assert phase["phase"] == "scanning"
    assert "scanning" in phase["label"]
    assert phase["detail"].get("niche") == "cs2"
    assert "cs2" in phase["summary"]

    # The live fragment (polled every 5s) renders the phase.
    r = client.get("/activity/live")
    assert r.status_code == 200
    assert "scanning" in r.text


def test_phase_started_at_bumps_only_on_change(dbs):
    m = MarketMemory(dbs["memory_path"])
    m.update_orchestrator_phase("idle", {})
    started = m.get_orchestrator_state()["phase_started_at"]
    # Same phase, new detail — start time is preserved.
    m.update_orchestrator_phase("idle", {"interval_seconds": 300})
    st = m.get_orchestrator_state()
    assert st["phase_started_at"] == started
    assert st["phase_detail"].get("interval_seconds") == 300
    # A real transition stamps a new phase value.
    m.update_orchestrator_phase("auditing", {})
    assert m.get_orchestrator_state()["phase"] == "auditing"
    m.close()


def test_recent_events_newest_first(dbs):
    events = act.get_recent_events(dbs["memory_path"], dbs["ledger_path"],
                                   since_minutes=60)
    assert events, "seed scenario should yield recent events"
    epochs = [e["at_epoch"] for e in events]
    assert epochs == sorted(epochs, reverse=True)
    # The unified timeline spans multiple source tables.
    types = {e["type"] for e in events}
    assert "decision" in types
    assert "settlement" in types
    assert {"icon", "at", "text", "color"} <= set(events[0])


def test_rollup_aggregates(dbs):
    hour = act.get_rollup(dbs["memory_path"], dbs["ledger_path"], window_hours=1)
    assert hour["predictions_total"] >= 2
    assert hour["decisions_committed"] >= 1
    assert hour["settlements_resolved"] >= 1
    # The 24h window carries the extra track-record delta block.
    day = act.get_rollup(dbs["memory_path"], dbs["ledger_path"], window_hours=24)
    assert "track_record_delta" in day
    assert day["track_record_delta"]["decisions_made"] >= 1


def test_stale_phase_flagged_red():
    # A phase last updated long ago reads as stale (orchestrator likely down).
    import tempfile
    import os
    path = os.path.join(tempfile.mkdtemp(), "m.sqlite")
    m = MarketMemory(path)
    m.update_orchestrator_phase("scanning", {})
    # Backdate the heartbeat well past the staleness threshold.
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    m._execute("UPDATE orchestrator_state SET last_updated_at=? WHERE state_id=1",
               (old,))
    m.close()
    phase = act.get_current_phase(path)
    assert phase["stale"] is True
    assert phase["color"] == "red"
