"""Read-only memory views return the right shapes against a seeded DB."""

from dashboard.data import memory_reader as mr


def test_active_predictions_shape_and_latest_join(dbs):
    rows = mr.get_active_predictions(dbs["memory_path"], "chess")
    ids = {r["market_id"] for r in rows}
    assert "KXC-1" in ids and "KXC-2" not in ids        # settled excluded
    kxc1 = next(r for r in rows if r["market_id"] == "KXC-1")
    # Latest prediction is joined (the second record, model_prob 0.44).
    assert kxc1["model_prob"] == 0.44
    assert kxc1["decision"] == "PASS"
    assert kxc1["following"] is True
    assert kxc1["subject_a"] == "Carlsen"


def test_active_predictions_status_filter(dbs):
    followed = mr.get_active_predictions(dbs["memory_path"], "chess",
                                         status="followed")
    assert {r["market_id"] for r in followed} == {"KXC-1"}
    unfollowed = mr.get_active_predictions(dbs["memory_path"], "chess",
                                           status="unfollowed")
    assert "KXC-1" not in {r["market_id"] for r in unfollowed}


def test_settled_markets(dbs):
    settled = mr.get_settled_markets(dbs["memory_path"], "chess")
    assert {r["market_id"] for r in settled} == {"KXC-2"}
    assert settled[0]["outcome_yes"] is True


def test_prediction_detail_history(dbs):
    detail = mr.get_prediction_detail(dbs["memory_path"], "KXC-1")
    assert detail["market"]["market_id"] == "KXC-1"
    assert len(detail["prediction_history"]) == 2       # both records, in order
    assert detail["latest"]["model_prob"] == 0.44
    assert detail["data_wishlist"][0]["data_source"] == "fide_blitz_api"


def test_prediction_detail_missing(dbs):
    assert mr.get_prediction_detail(dbs["memory_path"], "NOPE") == {}


def test_subject_history(dbs):
    hist = mr.get_subject_history(dbs["memory_path"], "chess", "Nakamura")
    assert hist and all("settled_at" in h for h in hist)


def test_data_wishlist_and_capabilities(dbs):
    wl = mr.get_data_wishlist_log(dbs["memory_path"])
    assert wl[0]["data_source"] == "fide_blitz_api"
    assert wl[0]["times_requested"] >= 1
    caps = mr.get_capability_status(dbs["memory_path"])
    assert any(c["name"] == "chess_player_resolver" and c["status"] == "online"
               for c in caps)


def test_niche_overview_counts(dbs):
    ov = mr.get_niche_overview(dbs["memory_path"], "chess")
    assert ov["watching"] == 1                          # only KXC-1 unsettled
    assert ov["followed"] == 1
    assert ov["predictions_24h"] >= 2


def test_known_niches_and_player_handle(dbs):
    assert "chess" in mr.get_known_niches(dbs["memory_path"])
    handle = mr.get_player_handle(dbs["memory_path"], "Carlsen")
    assert handle["handle"] == "MagnusCarlsen" and handle["blitz_rating"] == 3200


def test_liveness_pulse_epoch(dbs):
    """The dedicated process-liveness pulse round-trips; absent → 0.0."""
    from store.market_memory import MarketMemory
    assert mr.get_liveness_pulse_epoch(dbs["memory_path"]) == 0.0
    m = MarketMemory(dbs["memory_path"])
    m.set_system_state("liveness_pulse", {"pulse_at": 1781575309.0, "pid": 123})
    m.close()
    assert mr.get_liveness_pulse_epoch(dbs["memory_path"]) == 1781575309.0


def test_missing_database_returns_empty(tmp_path):
    # A path that was never migrated must degrade to [] not raise.
    empty = str(tmp_path / "nonexistent.sqlite")
    # ro_connect on a missing file raises; reader guards 'no such table' only,
    # so use a real-but-bare DB.
    import sqlite3
    sqlite3.connect(empty).close()
    assert mr.get_active_predictions(empty, "chess") == []
