"""output_feed: the versioned publication contract between the engine and a
consumer product. Pins the v1 angle row shape, the append-only immutability of
published angles (stable angle_id), and the assembled feed document (games,
angles, track record, suppression honesty, predictability ranking)."""

from output_feed import (DISCLAIMER, FEED_STATE_KEY, FEED_VERSION, build_feed,
                         publish_feed_snapshot, publish_game_angles)
from output_feed.schema import angle_row, angle_view, confidence_tier
from store.market_memory import MarketMemory


def _card(player="Big Slugger", market_type="player_home_run", game_pk=777):
    return {
        "game_pk": game_pk, "player": player, "player_id": 42,
        "player_team": "TOR", "market_type": market_type, "line": 1,
        "threshold_mode": "at_least", "side": "YES",
        "headline": "BACK — Big Slugger is a real threat to homer",
        "model_prob": 0.19, "baseline": 0.11, "confidence": 0.72,
        "conviction": 0.06, "date_ct": "2026-07-02",
        "line_label": "1+ HR", "strength": "strong",
        "predictability_tier": "medium", "predictability_score": 0.55,
        "reasons": ["hits HR in 5% of PAs", "faces a homer-prone starter"],
        "evidence": {"validation_flags": []},
    }


def _game(pk=777):
    return {"game_id": pk, "home_team": "Toronto Blue Jays",
            "away_team": "New York Yankees",
            "game_datetime": "2026-07-02T23:07:00Z"}


# ------------------------------------------------------------------ schema
def test_confidence_tiers():
    assert confidence_tier(0.85) == "high"
    assert confidence_tier(0.5) == "medium"
    assert confidence_tier(0.2) == "low"
    assert confidence_tier(None) is None


def test_angle_row_carries_the_v1_contract_fields():
    row = angle_row(_card(), _game(), thesis_ledger_id=9,
                    date_ct="2026-07-02", published_at="2026-07-02T20:00:00Z")
    assert row["feed_version"] == FEED_VERSION
    assert row["home_team"] == "Toronto Blue Jays"
    assert row["first_pitch"] == "2026-07-02T23:07:00Z"
    assert row["bet_type_label"] == "Player Home Run"
    assert row["confidence_tier"] == "high"
    assert row["predictability_tier"] == "medium"
    assert row["thesis_ledger_id"] == 9
    assert row["validation_gated"] == 1
    # The reasons round-trip through the stored JSON to the consumer view.
    view = angle_view(row)
    assert view["reasons"] == ["hits HR in 5% of PAs",
                               "faces a homer-prone starter"]
    assert view["validation_gated"] is True


# --------------------------------------------------------------- publisher
def test_publish_is_durable_and_immutable_per_angle():
    mem = MarketMemory(":memory:")
    try:
        assert publish_game_angles(mem, _game(), [_card()]) == 1
        first = mem.output_feed.recent()[0]
        # Re-publication (same game re-attempted) never mutates or duplicates.
        changed = _card()
        changed["model_prob"] = 0.99
        publish_game_angles(mem, _game(), [changed])
        assert mem.output_feed.count() == 1
        assert mem.output_feed.recent()[0] == first
        # The stable id is retrievable directly.
        assert mem.output_feed.get_angle(first["angle_id"])["player"] \
            == "Big Slugger"
    finally:
        mem.close()


def test_publish_links_the_thesis_ledger_row():
    mem = MarketMemory(":memory:")
    try:
        mem.mlb_thesis.record(_card())      # the ledger row exists first
        publish_game_angles(mem, _game(), [_card()])
        row = mem.output_feed.recent()[0]
        expected = mem.mlb_thesis.ledger_id(777, "Big Slugger",
                                            "player_home_run")
        assert expected is not None and row["thesis_ledger_id"] == expected
    finally:
        mem.close()


def test_publish_without_store_is_a_noop():
    assert publish_game_angles(None, _game(), [_card()]) == 0


# ------------------------------------------------------------------ reader
def test_build_feed_document_shape():
    mem = MarketMemory(":memory:")
    try:
        publish_game_angles(mem, _game(), [_card()])
        board = {"as_of": 1000.0, "games": [{
            "game_pk": 777, "home_team": "Toronto Blue Jays",
            "away_team": "New York Yankees",
            "game_datetime": "2026-07-02T23:07:00Z", "state": "pregame",
            "home_pitcher": "Ace Starter", "away_pitcher": "Soft Tosser",
            "intel": ["hitter-friendly park"], "theses": [{"x": 1}],
            "theses_status": "ready", "theses_reason": "",
            "props": [{"secret": "paid"}]}]}
        feed = build_feed(mem, board=board, scan_interval_seconds=300,
                          now_fn=lambda: 2000.0)
        assert feed["feed_version"] == FEED_VERSION
        assert feed["disclaimer"] == DISCLAIMER
        assert feed["scan"] == {"last_scan_at": 1000.0,
                                "scan_interval_seconds": 300}
        game = feed["games"][0]
        # Free tier: who/when/starters/intel + the angle COUNT — never the
        # angles or props themselves.
        assert game["home_pitcher"] == "Ace Starter"
        assert game["intel"] == ["hitter-friendly park"]
        assert game["n_angles"] == 1 and game["angles_status"] == "ready"
        assert "props" not in game and "theses" not in game
        # Paid tier: the published angle rides with its stable id + reasons.
        angles = [a for a in feed["angles"]
                  if a["date_ct"] == feed["date_ct"]]
        assert angles and angles[0]["angle_id"] >= 1
        assert angles[0]["reasons"]
        # Trust hook: the track record + suppression + predictability blocks
        # (epoch-2 additive: conviction segmentation + minutes self-grade).
        assert set(feed["track_record"]) == {"winrates", "roi", "calibration",
                                             "projection_accuracy", "clv",
                                             "by_confidence", "by_grade",
                                             "by_pickem_tier",
                                             "minutes_accuracy", "attribution",
                                             "suppressed"}
        assert "model_epoch" in feed          # additive top-level epoch label
        assert feed["bet_type_predictability"][0]["market_type"] \
            == "player_strikeouts"
    finally:
        mem.close()


def test_track_record_attribution_shows_scorecard_never_the_dampeners():
    mem = MarketMemory(":memory:")
    try:
        # No report yet → honest null (the site falls back to nothing).
        feed = build_feed(mem, board={"as_of": 1.0, "games": []},
                          now_fn=lambda: 2000.0)
        assert feed["track_record"]["attribution"] is None

        # The nightly run stored a report: the feed carries the customer
        # scorecard (factors + miss autopsy) but NOT the internal dampeners.
        mem.system.set_system_state("mlb_attribution", {
            "as_of": "2026-07-17T09:00:00+00:00", "date_ct": "2026-07-17",
            "epoch": None, "settled": 87,
            "factors": [{"key": "usage_factor", "label": "Usage bump",
                         "n": 87, "predicted": 0.60, "realized": 0.64,
                         "gap": 0.04, "verdict": "earning"}],
            "misses": {"n": 31, "projection_misses": 18, "line_misses": 13,
                       "near_misses": 11, "blowout_misses": 6},
            "dampeners": {"pace_factor": 0.75}})
        feed = build_feed(mem, board={"as_of": 1.0, "games": []},
                          now_fn=lambda: 2000.0)
        attr = feed["track_record"]["attribution"]
        assert attr["factors"][0]["verdict"] == "earning"
        assert attr["misses"]["near_misses"] == 11
        assert attr["as_of"] == "2026-07-17T09:00:00+00:00"
        assert "dampeners" not in attr and "settled" not in attr

        # An empty-sample report is still null — no fake zero panel.
        mem.system.set_system_state("mlb_attribution", {
            "as_of": "x", "date_ct": "d", "epoch": None, "settled": 0,
            "factors": [], "misses": {"n": 0}, "dampeners": {}})
        feed = build_feed(mem, board={"as_of": 1.0, "games": []},
                          now_fn=lambda: 2000.0)
        assert feed["track_record"]["attribution"] is None
    finally:
        mem.close()


def test_track_record_includes_gate_suppressions():
    mem = MarketMemory(":memory:")
    try:
        mem.mlb_thesis.record_rejection(
            {"game_pk": 1, "player": "Ghost", "market_type": "player_hits",
             "side": "YES"}, "scratched:injury", date_ct="2026-07-02")
        feed = build_feed(mem, board={})
        assert feed["track_record"]["suppressed"] == {
            "total": 1, "by_reason": {"scratched:injury": 1}}
    finally:
        mem.close()


def test_snapshot_publishes_to_the_versioned_key():
    mem = MarketMemory(":memory:")
    try:
        publish_feed_snapshot(mem, board={"as_of": 1.0, "games": []},
                              scan_interval_seconds=300)
        stored = mem.system.get_system_state(FEED_STATE_KEY)
        assert stored["feed_version"] == FEED_VERSION
        assert stored["scan"]["last_scan_at"] == 1.0
    finally:
        mem.close()


def test_snapshot_never_raises_without_memory():
    publish_feed_snapshot(None)          # must be a silent no-op


def test_feed_surfaces_angle_throughput():
    mem = MarketMemory(":memory:")
    try:
        # Scan-only fields (gate suppressions) pass through from the snapshot...
        mem.system.set_system_state("mlb_angle_metrics", {
            "angles_suppressed_total": 2,
            "angles_suppressed_by_reason": {"scratched:injury": 2}})
        feed = build_feed(mem, board={})
        tp = feed["throughput"]
        assert tp["angles_suppressed_total"] == 2
        assert tp["angles_suppressed_by_reason"] == {"scratched:injury": 2}
        # ...but the game/angle counters are DERIVED from the shipped arrays, so
        # an empty board reports zeros regardless of any stale snapshot value.
        assert tp["games_in_window"] == 0
        assert tp["angles_published_today"] == 0
        assert tp["empty_cycle"] is False
    finally:
        mem.close()


def test_throughput_counters_match_the_games_and_angles_shipped():
    # The counters must agree with games[]/angles[] in the SAME document — the
    # drift bug where throughput reported 0 games while games[] had a full slate.
    mem = MarketMemory(":memory:")
    try:
        publish_game_angles(mem, _game(777), [_card()])      # 1 angle, game 777
        # A stale snapshot with contradictory counts must NOT win.
        mem.system.set_system_state("mlb_angle_metrics", {
            "games_in_window": 0, "games_with_angles": 8,
            "angles_published_today": 0})
        board = {"as_of": 1.0, "games": [
            {"game_pk": 777, "state": "pregame",
             "theses": [], "theses_status": "ready"},
            {"game_pk": 778, "state": "pregame",
             "theses": [], "theses_status": "empty"},
            {"game_pk": 779, "state": "final",
             "theses": [], "theses_status": None}]}
        feed = build_feed(mem, board=board, now_fn=lambda: 1.0)
        tp, games, angles = (feed["throughput"], feed["games"], feed["angles"])
        # Every counter equals what the shipped arrays actually say.
        assert tp["games_finalized"] == sum(
            1 for g in games if g["state"] == "final") == 1
        assert tp["games_in_window"] + tp["games_finalized"] == len(games) == 3
        assert tp["games_with_angles"] == sum(
            1 for g in games if g["n_angles"] > 0) == 1
        assert tp["games_no_angles"] == 1                    # 778 cleared empty
        assert tp["angles_published_today"] == len(angles) == 1
    finally:
        mem.close()
