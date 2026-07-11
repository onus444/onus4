"""On-demand marketing: the phone-tapped batch picks only games about to start,
dedups against what's already posted, always replies with something, and the
feed→scanner trigger file is a one-shot signal."""

from datetime import datetime, timezone

from niches.mlb.marketing.pack import STATE_KEY, run_now
from output_feed.schema import angle_row
from output_feed.signals import (consume_marketing_run, marketing_run_trigger_path,
                                 request_marketing_run)
from store.market_memory import MarketMemory


class _Cfg:
    pass


# 8:00pm CDT on 2026-07-08 (01:00 UTC next day).
_NOW = datetime(2026, 7, 9, 1, 0, 0, tzinfo=timezone.utc).timestamp()
_DATE = "2026-07-08"


def _card(pk, player, mtype="player_strikeouts"):
    return {"game_pk": pk, "player": player, "player_id": 1, "player_team": "TOR",
            "market_type": mtype, "side": "OVER", "line": 6.5,
            "line_label": "7+ Ks", "confidence": 0.74, "strength": "strong",
            "market_verdict": "+EV", "grade": "prime", "headline": "K",
            "reasons": ["whiff stuff"]}


def _publish(mem, pk, player, first_pitch):
    game = {"home_team": "TOR", "away_team": "NYY", "game_datetime": first_pitch}
    mem.output_feed.append(angle_row(_card(pk, player), game, date_ct=_DATE,
                                     published_at="2026-07-09T01:00:00Z",
                                     stage="final"))


def test_on_demand_picks_only_upcoming_games(tmp_path):
    mem = MarketMemory(str(tmp_path / "m.sqlite"))
    try:
        _publish(mem, 10, "Soon", "2026-07-09T01:40:00Z")   # starts 40m out
        _publish(mem, 11, "Later", "2026-07-09T02:08:00Z")  # starts ~1h out
        _publish(mem, 12, "Started", "2026-07-08T23:00:00Z")  # already underway
        specs = run_now(mem, _Cfg(), _NOW)
        # Header + the two UPCOMING picks; the already-started game is excluded.
        assert "on-demand" in specs[0]["content"].lower()
        posted = "\n".join(s["content"] for s in specs[1:])
        assert "Soon 7+ Ks" in posted and "Later 7+ Ks" in posted
        assert "Started" not in posted
        # All marketing-flagged so the marketing-only channel accepts them.
        assert all(s["marketing"] for s in specs)
        state = mem.system.get_system_state(STATE_KEY)
        assert len(state["batches"]) == 1
        b = state["batches"][0]
        assert b["kind"] == "ondemand" and len(b["angle_ids"]) == 2
    finally:
        mem.close()


def test_on_demand_dedups_and_then_reports_nothing(tmp_path):
    mem = MarketMemory(str(tmp_path / "m.sqlite"))
    try:
        _publish(mem, 10, "Soon", "2026-07-09T01:40:00Z")
        run_now(mem, _Cfg(), _NOW)                     # posts Soon
        # Second tap: nothing new → a single honest 'nothing yet' note.
        specs = run_now(mem, _Cfg(), _NOW)
        assert len(specs) == 1
        assert "nothing fresh" in specs[0]["content"].lower()
        assert specs[0]["marketing"] is True
    finally:
        mem.close()


def test_trigger_file_is_a_one_shot_signal(tmp_path, monkeypatch):
    monkeypatch.setenv("ONUS4_MEMORY", str(tmp_path / "m.sqlite"))
    assert consume_marketing_run() is False          # nothing pending
    assert request_marketing_run() is True           # feed drops the note
    import os
    assert os.path.exists(marketing_run_trigger_path())
    assert consume_marketing_run() is True           # scanner claims it once
    assert consume_marketing_run() is False          # and only once
