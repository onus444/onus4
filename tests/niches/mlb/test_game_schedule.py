"""game_schedule.due_deliveries: daily preview once per CT day, per-game
props-ready card at the lead window, now-live on transition, all deduped."""

import types
from datetime import datetime, timezone

from niches.mlb.game_schedule import due_deliveries
from niches.mlb.slate import LIVE


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _board(now, minutes_out=30, state="pregame", props=None):
    game = {"game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
            "venue": "PNC Park", "state": state,
            "game_datetime": _iso(now + minutes_out * 60),
            "actionable_props": props or []}
    return {"games": [game], "top_candidates": props or []}


def _cfg(lead=60):
    # These tests exercise the props-ready (Kalshi) card delivery + dedup, so the
    # Kalshi pipeline is enabled (it is off by default in production).
    return types.SimpleNamespace(mlb_game_alert_lead_minutes=lead,
                                 kalshi_pipeline_enabled=True)


def test_preview_and_props_card_fire_then_dedup():
    now = 1_000_000.0
    specs, state = due_deliveries(_board(now, minutes_out=30), now, _cfg(),
                                  {}, "2026-06-21")
    titles = [s["embed"]["title"] for s in specs]
    assert any("Today's slate" in t for t in titles)
    assert any("bet these" in t for t in titles)
    # Re-running with the returned state emits nothing (same day, same window).
    specs2, _ = due_deliveries(_board(now, minutes_out=30), now + 60, _cfg(),
                               state, "2026-06-21")
    assert specs2 == []


def test_props_card_held_until_lead_window():
    now = 1_000_000.0
    # 3h out, 60-min lead → no props card, but the preview still fires.
    specs, _ = due_deliveries(_board(now, minutes_out=180), now, _cfg(60),
                              {}, "2026-06-21")
    titles = [s["embed"]["title"] for s in specs]
    assert any("Today's slate" in t for t in titles)
    assert not any("bet these" in t for t in titles)


def test_preview_fires_again_on_new_ct_day():
    now = 1_000_000.0
    _, state = due_deliveries(_board(now), now, _cfg(), {}, "2026-06-21")
    specs, _ = due_deliveries(_board(now + 86400), now + 86400, _cfg(),
                              state, "2026-06-22")
    assert any("Today's slate" in s["embed"]["title"] for s in specs)


def test_live_card_on_transition_once():
    now = 1_000_000.0
    specs, state = due_deliveries(_board(now, state=LIVE), now, _cfg(), {},
                                  "2026-06-21")
    assert any("NOW LIVE" in s["embed"]["title"] for s in specs)
    specs2, _ = due_deliveries(_board(now, state=LIVE), now + 60, _cfg(),
                               state, "2026-06-21")
    assert specs2 == []


def test_old_marks_pruned_preview_date_retained():
    now = 1_000_000.0
    stale = {"pregame:99": now - 3 * 86400,   # 3 days old → pruned
             "slate_preview_date": "2026-06-21"}
    _, state = due_deliveries({"games": []}, now, _cfg(), stale, "2026-06-21")
    assert "pregame:99" not in state
    assert state["slate_preview_date"] == "2026-06-21"
