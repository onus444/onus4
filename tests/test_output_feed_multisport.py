"""Multi-sport feed seam: rows are tagged with their sport, per-sport reads
never blur, MLB's v1 surface is unchanged (default sport everywhere), and each
sport's snapshot lives under its own state key (MLB keeps output_feed_v1)."""

from output_feed.publisher import (FEED_STATE_KEY, feed_state_key,
                                   publish_feed_snapshot)
from output_feed.reader import build_feed
from output_feed.schema import angle_row, angle_view, result_row
from store.market_memory import MarketMemory


def _card(pk, player, mtype="player_strikeouts"):
    return {"game_pk": pk, "player": player, "player_id": 1, "player_team": "X",
            "market_type": mtype, "side": "OVER", "line": 6.5,
            "line_label": "7+ Ks", "confidence": 0.7, "headline": "h",
            "reasons": []}


def _append(mem, pk, player, sport, mtype):
    mem.output_feed.append(angle_row(
        _card(pk, player, mtype), {"home_team": "H", "away_team": "A",
                                   "game_datetime": "2026-07-13T23:00:00Z"},
        date_ct="2026-07-13", published_at="t", sport=sport))


def test_rows_carry_sport_and_reads_scope_by_it():
    mem = MarketMemory(":memory:")
    try:
        _append(mem, 1, "Mlb Guy", "mlb", "player_strikeouts")
        _append(mem, 2, "Wnba Star", "wnba", "wnba_player_points")
        # Sport-scoped reads never blur.
        mlb = mem.output_feed.angles_for_date("2026-07-13", "mlb")
        wnba = mem.output_feed.angles_for_date("2026-07-13", "wnba")
        assert [r["player"] for r in mlb] == ["Mlb Guy"]
        assert [r["player"] for r in wnba] == ["Wnba Star"]
        assert angle_view(wnba[0])["sport"] == "wnba"
        # The pre-multi-sport call shape (no sport) still returns everything.
        assert len(mem.output_feed.angles_for_date("2026-07-13")) == 2
    finally:
        mem.close()


def test_results_carry_sport_and_scope():
    mem = MarketMemory(":memory:")
    try:
        _append(mem, 1, "Mlb Guy", "mlb", "player_strikeouts")
        _append(mem, 2, "Wnba Star", "wnba", "wnba_player_points")
        a_mlb = mem.output_feed.angles_for_date("2026-07-13", "mlb")[0]
        a_wnba = mem.output_feed.angles_for_date("2026-07-13", "wnba")[0]
        for row, sport in ((a_mlb, "mlb"), (a_wnba, "wnba")):
            mem.output_feed.append_result(result_row(
                {"game_pk": row["game_pk"], "player": row["player"],
                 "market_type": row["market_type"], "actual": 5, "call_hit": 1},
                angle_id=row["angle_id"], published_at="t", sport=sport))
        assert [r["sport"] for r in
                mem.output_feed.recent_results(sport="wnba")] == ["wnba"]
        assert len(mem.output_feed.recent_results()) == 2   # unscoped: all
    finally:
        mem.close()


def test_default_feed_is_mlb_and_excludes_other_sports():
    mem = MarketMemory(":memory:")
    try:
        # The feed reads its OWN notion of "today" (Central), so file the angles
        # under that same date — otherwise this flakes for the ~6h each night
        # when UTC has crossed midnight but Central hasn't.
        from output_feed.reader import _today_ct
        today = _today_ct()
        for sport, player, mtype in (("mlb", "Mlb Guy", "player_strikeouts"),
                                     ("wnba", "Wnba Star",
                                      "wnba_player_points")):
            mem.output_feed.append(angle_row(
                _card(9 if sport == "mlb" else 10, player, mtype),
                {"home_team": "H", "away_team": "A"},
                date_ct=today, published_at="t", sport=sport))
        doc = build_feed(mem)                      # default: the MLB document
        assert doc["sport"] == "mlb"
        assert [a["player"] for a in doc["angles"]] == ["Mlb Guy"]
        wdoc = build_feed(mem, sport="wnba")
        assert wdoc["sport"] == "wnba"
        assert [a["player"] for a in wdoc["angles"]] == ["Wnba Star"]
        # An un-onboarded sport never inherits MLB's predictability ranking.
        assert wdoc["bet_type_predictability"] == []
    finally:
        mem.close()


def test_snapshot_keys_per_sport_mlb_keeps_v1():
    assert feed_state_key() == FEED_STATE_KEY == "output_feed_v1"
    assert feed_state_key("wnba") == "output_feed_v1_wnba"
    mem = MarketMemory(":memory:")
    try:
        publish_feed_snapshot(mem, board={"games": []})
        publish_feed_snapshot(mem, board={"games": []}, sport="wnba")
        v1 = mem.system.get_system_state("output_feed_v1")
        w = mem.system.get_system_state("output_feed_v1_wnba")
        assert v1["sport"] == "mlb" and w["sport"] == "wnba"
    finally:
        mem.close()


def test_publish_game_angles_default_stager_for_a_new_sport():
    # A sport with no stage_fn publishes at the final-implied stage, no caveats.
    from output_feed.publisher import publish_game_angles
    mem = MarketMemory(":memory:")
    try:
        n = publish_game_angles(
            mem, {"home_team": "H", "away_team": "A"},
            [_card(50, "Wnba Star", "wnba_player_points")],
            final=False, sport="wnba")
        assert n == 1
        row = mem.output_feed.angles_for_game(50)[0]
        assert row["sport"] == "wnba"
        assert row["stage"] == "preliminary" and row["caveat"] is None
    finally:
        mem.close()
