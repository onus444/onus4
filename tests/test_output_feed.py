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
        # Trust hook: the track record + suppression + predictability blocks.
        assert set(feed["track_record"]) == {"winrates", "roi", "calibration",
                                             "projection_accuracy", "clv",
                                             "by_confidence", "suppressed"}
        assert feed["bet_type_predictability"][0]["market_type"] \
            == "player_strikeouts"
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
        mem.system.set_system_state("mlb_angle_metrics", {
            "games_in_window": 6, "angles_published_today": 11,
            "empty_cycle": False, "angles_suppressed_total": 2})
        feed = build_feed(mem, board={})
        assert feed["throughput"]["games_in_window"] == 6
        assert feed["throughput"]["angles_published_today"] == 11
        assert feed["throughput"]["empty_cycle"] is False
    finally:
        mem.close()
