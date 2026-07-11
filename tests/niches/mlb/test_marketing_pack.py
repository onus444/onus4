"""Marketing pack orchestration: the day's posts are BATCHES — the once-a-day
scheduled batch plus one per on-demand tap. Each batch is its own thread (own
opener + numbered picks) and later its own numbered receipts with its own receipts
opener; batches never block one another. All deduped, all read-only over the
published-angle record."""

from datetime import datetime, timezone

from niches.mlb.marketing.pack import STATE_KEY, due_marketing, run_now
from output_feed.schema import angle_row, result_row
from store.market_memory import MarketMemory


class _Cfg:
    pass                       # cfg_get falls back to defaults for every knob


# 11:00 CDT on 2026-07-08 (16:00 UTC) — past the default 11am send hour.
_NOW = datetime(2026, 7, 8, 16, 0, 0, tzinfo=timezone.utc).timestamp()
_BEFORE = datetime(2026, 7, 8, 13, 0, 0, tzinfo=timezone.utc).timestamp()  # 8am CT
_DATE = "2026-07-08"


def _card(pk, player, conf=0.74, grade="prime"):
    return {"game_pk": pk, "player": player, "player_id": 1, "player_team": "TOR",
            "market_type": "player_strikeouts", "side": "OVER", "line": 6.5,
            "line_label": "7+ Ks", "confidence": conf, "strength": "strong",
            "market_verdict": "+EV", "grade": grade, "headline": "K",
            "reasons": ["big whiff stuff"]}


def _game(pk, first_pitch="2026-07-08T23:07:00Z"):
    return {"home_team": "Toronto Blue Jays", "away_team": "New York Yankees",
            "game_datetime": first_pitch}


def _seed(mem):
    # 2 games (10 has two picks, 11 has one) + a low-confidence one that's filtered.
    for pk, player in ((10, "Ace"), (10, "Deuce"), (11, "Trey")):
        mem.output_feed.append(angle_row(
            _card(pk, player), _game(pk), date_ct=_DATE,
            published_at="2026-07-08T16:00:00Z", stage="final"))
    mem.output_feed.append(angle_row(
        _card(12, "Weakling", conf=0.30), _game(12), date_ct=_DATE,
        published_at="2026-07-08T16:00:00Z", stage="final"))


def test_scheduled_batch_fires_once_after_the_send_hour_and_records_state():
    mem = MarketMemory(":memory:")
    try:
        _seed(mem)
        # Before the send hour → nothing.
        assert due_marketing(mem, _Cfg(), _BEFORE) == []
        # After the hour → opener(2) + one card per qualifying pick (3, low-conf
        # dropped).
        specs = due_marketing(mem, _Cfg(), _NOW)
        assert len(specs) == 5                       # opener(2) + 3 picks
        assert "THREAD OPENER" in specs[0]["content"]
        assert "image prompt" in specs[1]["content"].lower()   # the one image
        assert "Angle 1/3" in specs[2]["content"]    # first reply, numbered
        assert "image prompt" not in specs[2]["content"].lower()   # replies text-only
        st = mem.system.get_system_state(STATE_KEY)
        assert st["picks_sent_at"] is not None
        assert len(st["batches"]) == 1
        b = st["batches"][0]
        assert b["kind"] == "scheduled" and len(b["angle_ids"]) == 3
        # Same day again → deduped (no re-post, nothing settled yet).
        assert due_marketing(mem, _Cfg(), _NOW) == []
    finally:
        mem.close()


def _settle(mem, pk, player, actual, hit):
    ang = [a for a in mem.output_feed.angles_for_game(pk)
           if a["player"] == player][0]
    mem.output_feed.append_result(result_row(
        {"game_pk": pk, "player": player, "market_type": "player_strikeouts",
         "actual": actual, "projected_stat": "strikeouts", "call_hit": hit,
         "note": "x"}, angle_id=ang["angle_id"],
        published_at="2026-07-09T02:00:00Z"))


def test_receipts_trickle_but_strictly_in_order_within_a_batch():
    mem = MarketMemory(":memory:")
    try:
        _seed(mem)
        due_marketing(mem, _Cfg(), _NOW)                     # post the picks (1,2,3)
        # #1 settles → its receipt trickles out right away, behind the opener.
        _settle(mem, 10, "Ace", 8, 1)
        specs = due_marketing(mem, _Cfg(), _NOW)
        assert len(specs) == 3                               # opener(2) + receipt 1/3
        assert "RECEIPTS OPENER" in specs[0]["content"]
        assert "1/3" in specs[2]["content"]
        # #3 settles BEFORE #2 → held back, so nothing posts out of order.
        _settle(mem, 11, "Trey", 2, 0)
        assert due_marketing(mem, _Cfg(), _NOW) == []
        # #2 settles → now 2/3 then 3/3 flow out, in order (opener already sent).
        _settle(mem, 10, "Deuce", 9, 1)
        specs = due_marketing(mem, _Cfg(), _NOW)
        assert len(specs) == 2
        assert "2/3" in specs[0]["content"] and "3/3" in specs[1]["content"]
        assert due_marketing(mem, _Cfg(), _NOW) == []        # deduped
    finally:
        mem.close()


def test_ondemand_is_a_separate_batch_and_does_not_block_the_scheduled_one():
    mem = MarketMemory(":memory:")
    try:
        _seed(mem)
        due_marketing(mem, _Cfg(), _NOW)                     # scheduled batch (3)
        # A new game about to start → on-demand tap posts it as its OWN batch.
        mem.output_feed.append(angle_row(
            _card(20, "Fresh"), _game(20, first_pitch="2026-07-08T23:40:00Z"),
            date_ct=_DATE, published_at="2026-07-08T16:00:00Z", stage="final"))
        od = run_now(mem, _Cfg(), _NOW)
        assert "ON-DEMAND OPENER" in od[0]["content"]        # its own opener
        assert "Angle 1/1" in od[2]["content"]               # numbered within batch
        st = mem.system.get_system_state(STATE_KEY)
        assert [b["kind"] for b in st["batches"]] == ["scheduled", "ondemand"]
        # The on-demand game settles while the scheduled games are still unsettled.
        _settle(mem, 20, "Fresh", 7, 1)
        specs = due_marketing(mem, _Cfg(), _NOW)
        # The on-demand batch's receipt flows (its own opener + 1/1) even though
        # the scheduled batch is blocked on its unsettled #1 — batches don't
        # block each other.
        assert any("ON-DEMAND RECEIPTS OPENER" in s["content"] for s in specs)
        assert any("Receipt 1/1" in s["content"] for s in specs)
        # The scheduled batch's own receipts opener did NOT fire (still blocked).
        assert not any(("RECEIPTS OPENER" in s["content"]
                        and "ON-DEMAND" not in s["content"]) for s in specs)
    finally:
        mem.close()


def test_heads_up_note_when_no_spread_yet_then_batch_fires():
    mem = MarketMemory(":memory:")
    try:
        # Only ONE game has angles at the send hour → not a spread → post a
        # one-time 'oven warming' heads-up, not a lone one-game batch.
        for player in ("Ace", "Deuce"):
            mem.output_feed.append(angle_row(
                _card(10, player), _game(10), date_ct=_DATE,
                published_at="2026-07-08T16:00:00Z", stage="final"))
        specs = due_marketing(mem, _Cfg(), _NOW)
        assert len(specs) == 1 and "afternoon" in specs[0]["content"].lower()
        st = mem.system.get_system_state(STATE_KEY)
        assert st["picks_sent_at"] is None and st["status_note_sent"] is True
        assert st["batches"] == []
        # Same scan again → the note doesn't repeat, still no batch.
        assert due_marketing(mem, _Cfg(), _NOW) == []
        # A 2nd game publishes → now it's a real spread → the batch fires.
        mem.output_feed.append(angle_row(
            _card(11, "Trey"), _game(11), date_ct=_DATE,
            published_at="2026-07-08T16:00:00Z", stage="final"))
        specs = due_marketing(mem, _Cfg(), _NOW)
        assert any("OPENER" in s["content"] for s in specs)
        assert mem.system.get_system_state(STATE_KEY)["picks_sent_at"] is not None
    finally:
        mem.close()


def test_solid_and_prime_market_but_pass_never_does():
    # Default (prime_only off): prime + solid angles across 2 games post; a pass
    # is dropped. Receipts/hook/threads are unchanged — only the gate widened.
    mem = MarketMemory(":memory:")
    try:
        for pk, player, grade in ((10, "Prime", "prime"), (11, "Solid", "solid"),
                                  (12, "Nope", "pass")):
            mem.output_feed.append(angle_row(
                _card(pk, player, grade=grade), _game(pk), date_ct=_DATE,
                published_at="2026-07-08T16:00:00Z", stage="final"))
        due_marketing(mem, _Cfg(), _NOW)
        b = mem.system.get_system_state(STATE_KEY)["batches"][0]
        players = {mem.output_feed.get_angle(a)["player"] for a in b["angle_ids"]}
        assert players == {"Prime", "Solid"}        # both graded, the pass dropped
    finally:
        mem.close()


def test_disabled_is_a_silent_noop():
    mem = MarketMemory(":memory:")
    try:
        _seed(mem)

        class _Off:
            mlb_marketing_enabled = False

        assert due_marketing(mem, _Off(), _NOW) == []
        assert mem.system.get_system_state(STATE_KEY) is None
    finally:
        mem.close()
