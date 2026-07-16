"""Epoch-2 track-record surfaces: by_grade / by_pickem_tier conviction
segmentation, minutes_accuracy, feed.model_epoch, and epoch scoping (the record
shows only the current model's settled outcomes for a sport that declares one)."""

from output_feed.reader import build_feed
from store.market_memory import MarketMemory


def _settle(repo, player, market_type, won, *, grade, pickem, epoch,
            confidence=0.7):
    repo.record({"game_pk": 1, "player": player, "market_type": market_type,
                 "side": "YES", "line": 14.5, "threshold_mode": "over",
                 "model_prob": 0.6, "confidence": confidence, "grade": grade,
                 "pickem_tier": pickem, "model_epoch": epoch})
    rid = next(r["id"] for r in repo.pending_for_game(1)
               if r["player"] == player)
    repo.settle(rid, won, 20.0 if won else 8.0)


def test_by_grade_and_by_pickem_segment_settled_performance():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.wnba_thesis
        # Prime/top calls all hit; solid/good calls split.
        for i in range(5):
            _settle(repo, f"Prime{i}", "wnba_player_points", True,
                    grade="prime", pickem="top", epoch=2)
        for i in range(4):
            _settle(repo, f"Solid{i}", "wnba_player_points", i % 2 == 0,
                    grade="solid", pickem="good", epoch=2)
        by_grade = {r["tier"]: r for r in repo.grade_hit_rates(epoch=2)}
        assert by_grade["prime"]["games"] == 5
        assert by_grade["prime"]["hit_rate"] == 1.0
        assert by_grade["solid"]["hit_rate"] == 0.5
        by_pick = {r["tier"]: r for r in repo.pickem_hit_rates(epoch=2)}
        assert by_pick["top"]["hit_rate"] == 1.0 and by_pick["good"]["games"] == 4
    finally:
        mem.close()


def test_track_record_is_scoped_to_the_current_epoch():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.wnba_thesis
        # Epoch-1 era: all losses. Epoch-2: all wins.
        for i in range(4):
            _settle(repo, f"Old{i}", "wnba_player_points", False,
                    grade="prime", pickem="top", epoch=1)
        for i in range(4):
            _settle(repo, f"New{i}", "wnba_player_points", True,
                    grade="prime", pickem="top", epoch=2)
        # The niche declares epoch 2 → the feed's record shows ONLY epoch-2.
        mem.system.set_system_state("wnba_model_epoch", 2)
        mem.system.set_system_state("wnba_minutes_accuracy",
                                    {"n": 42, "mae": 3.1, "bias": 1.2,
                                     "correction": -1.2})
        feed = build_feed(mem, board={"games": []}, sport="wnba")
        assert feed["model_epoch"] == 2
        prime = next(r for r in feed["track_record"]["by_grade"]
                     if r["tier"] == "prime")
        assert prime["games"] == 4 and prime["hit_rate"] == 1.0   # epoch-2 only
        # minutes self-grade surfaces {mae,bias,n} (correction stays internal).
        ma = feed["track_record"]["minutes_accuracy"]
        assert ma == {"n": 42, "mae": 3.1, "bias": 1.2}
    finally:
        mem.close()


def test_mlb_feed_is_unscoped_and_epoch_none():
    # MLB declares no epoch → model_epoch None, track record across all rows.
    mem = MarketMemory(":memory:")
    try:
        feed = build_feed(mem, board={"games": []})
        assert feed["model_epoch"] is None
        assert feed["track_record"]["minutes_accuracy"] == {
            "n": 0, "mae": None, "bias": None}
        assert feed["track_record"]["by_grade"] == []
    finally:
        mem.close()
