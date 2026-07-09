"""Marketing pack orchestration: the picks batch fires once/day after the CT
hour, records what it posted, and each posted pick's receipt trickles out once as
it settles — all deduped, all read-only over the published-angle record."""

from datetime import datetime, timezone

from niches.mlb.marketing.pack import STATE_KEY, due_marketing
from output_feed.schema import angle_row, result_row
from store.market_memory import MarketMemory


class _Cfg:
    pass                       # cfg_get falls back to defaults for every knob


# 11:00 CDT on 2026-07-08 (16:00 UTC) — past the default 11am send hour.
_NOW = datetime(2026, 7, 8, 16, 0, 0, tzinfo=timezone.utc).timestamp()
_BEFORE = datetime(2026, 7, 8, 13, 0, 0, tzinfo=timezone.utc).timestamp()  # 8am CT
_DATE = "2026-07-08"


def _card(pk, player, conf=0.74):
    return {"game_pk": pk, "player": player, "player_id": 1, "player_team": "TOR",
            "market_type": "player_strikeouts", "side": "OVER", "line": 6.5,
            "line_label": "7+ Ks", "confidence": conf, "strength": "strong",
            "market_verdict": "+EV", "headline": "K",
            "reasons": ["big whiff stuff"]}


def _game(pk):
    return {"home_team": "Toronto Blue Jays", "away_team": "New York Yankees",
            "game_datetime": "2026-07-08T23:07:00Z"}


def _seed(mem):
    # 2 games (10 has two picks, 11 has one) + a low-confidence one that's filtered.
    for pk, player in ((10, "Ace"), (10, "Deuce"), (11, "Trey")):
        mem.output_feed.append(angle_row(
            _card(pk, player), _game(pk), date_ct=_DATE,
            published_at="2026-07-08T16:00:00Z", stage="final"))
    mem.output_feed.append(angle_row(
        _card(12, "Weakling", conf=0.30), _game(12), date_ct=_DATE,
        published_at="2026-07-08T16:00:00Z", stage="final"))


def test_picks_pack_fires_once_after_the_send_hour_and_records_state():
    mem = MarketMemory(":memory:")
    try:
        _seed(mem)
        # Before the send hour → nothing.
        assert due_marketing(mem, _Cfg(), _BEFORE) == []
        # After the hour → a header + one card per qualifying pick (3, low-conf
        # dropped).
        specs = due_marketing(mem, _Cfg(), _NOW)
        # Opener (hook + image) as 2 messages, then one reply per pick.
        assert len(specs) == 5                       # opener(2) + 3 picks
        assert "OPENER" in specs[0]["content"]
        assert "image prompt" in specs[1]["content"].lower()   # the one image
        assert "Angle 1/3" in specs[2]["content"]    # first reply, numbered
        assert "image prompt" not in specs[2]["content"].lower()   # replies text-only
        state = mem.system.get_system_state(STATE_KEY)
        assert len(state["selected"]) == 3 and state["picks_sent_at"] is not None
        assert len(state["labels"]) == 3             # each pick's number recorded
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


def test_receipts_post_as_one_ordered_batch_when_all_settle():
    mem = MarketMemory(":memory:")
    try:
        _seed(mem)
        due_marketing(mem, _Cfg(), _NOW)                     # post the picks (3)
        # Only ONE of the three settled + it's before the cutoff → hold the batch
        # (no scattered out-of-order trickle).
        _settle(mem, 10, "Ace", 8, 1)
        assert due_marketing(mem, _Cfg(), _NOW) == []
        # The rest settle → the WHOLE receipts thread posts at once, in order.
        _settle(mem, 10, "Deuce", 9, 1)
        _settle(mem, 11, "Trey", 2, 0)
        specs = due_marketing(mem, _Cfg(), _NOW)
        assert len(specs) == 5                       # opener(2) + 3 receipts
        assert "RECEIPTS OPENER" in specs[0]["content"]
        # Receipts are numbered IN ORDER: 1/3, then 2/3, then 3/3.
        assert "1/3" in specs[2]["content"]
        assert "2/3" in specs[3]["content"]
        assert "3/3" in specs[4]["content"]
        # Deduped — the batch never posts twice.
        assert due_marketing(mem, _Cfg(), _NOW) == []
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
