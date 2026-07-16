"""The self-improvement layer: epoch-scoped learning (migration 46 — the
engine trains only on rows the CURRENT model produced), sided calibration
(threes-NO and threes-YES earn separate corrections), and minutes
accountability (projected-vs-actual graded, a bounded correction fed back)."""

from niches.basketball.epoch import MODEL_EPOCH
from niches.basketball.minutes_accountability import (minutes_report,
                                                      record_pair)
from props_core.calibration_shift import (apply_sided_shift,
                                          learn_sided_shifts)
from store.market_memory import MarketMemory


# ------------------------------------------------------------------- epoch
def _row(player, won, epoch=None, prob=0.6):
    return {"game_pk": 1, "player": player, "market_type":
            "wnba_player_points", "side": "YES", "line": 14.5,
            "threshold_mode": "over", "model_prob": prob,
            "market_prob": 0.55, "model_epoch": epoch}


def test_epoch_scopes_every_learning_read_and_null_is_epoch_one():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.wnba_thesis
        # Epoch-1 era rows (one explicitly, one NULL = implicit epoch 1): all
        # losses. Current-epoch rows: all wins.
        for i, (epoch, won) in enumerate([(1, 0), (None, 0),
                                          (MODEL_EPOCH, 1),
                                          (MODEL_EPOCH, 1)]):
            repo.record(_row(f"P{i}", won, epoch=epoch))
        for i, (_, won) in enumerate([(1, 0), (None, 0),
                                      (MODEL_EPOCH, 1), (MODEL_EPOCH, 1)]):
            rows = repo.pending_for_game(1)
            match = next(r for r in rows if r["player"] == f"P{i}")
            repo.settle(match["id"], bool(won), 20.0 if won else 8.0)
        # Unscoped (MLB's call shape): all four settle in.
        assert sum(r["games"] for r in repo.type_winrates()) == 4
        # Current-epoch scope: only the two wins the new engine produced.
        current = repo.type_winrates(epoch=MODEL_EPOCH)
        assert sum(r["games"] for r in current) == 2
        assert all(r["win_rate"] == 1.0 for r in current)
        # Epoch 1 = its own rows PLUS the NULL pre-tagging era.
        legacy = repo.type_winrates(epoch=1)
        assert sum(r["games"] for r in legacy) == 2
        assert all(r["win_rate"] == 0.0 for r in legacy)
        # The same scoping holds for the ROI/calibration/sample reads.
        assert all(r["win_rate"] == 1.0
                   for r in repo.type_roi(epoch=MODEL_EPOCH))
        assert repo.type_calibration(epoch=MODEL_EPOCH)[0]["games"] == 2
        assert len(repo.settled_sample(epoch=MODEL_EPOCH)) == 2
        assert len(repo.settled_sample()) == 4
    finally:
        mem.close()


def test_model_epoch_documents_the_current_engine():
    assert MODEL_EPOCH == 2          # bumped by the per-stat/game-script change


# --------------------------------------------------------- sided calibration
def test_sided_shifts_learn_each_half_separately():
    # Overs (hi bucket) run 15 points over-confident; unders (lo) are honest.
    settled = []
    for i in range(60):
        settled.append({"market_type": "wnba_player_threes", "side": "YES",
                        "model_prob": 0.62, "outcome": 1 if i % 5 == 0 else 0})
    # NO bets: outcome=1 means the event did NOT occur, so a 40% event rate
    # (honest vs the 0.40 prediction) is 60% wins.
    for i in range(60):
        settled.append({"market_type": "wnba_player_threes", "side": "NO",
                        "model_prob": 0.40, "outcome": 1 if i % 5 < 3 else 0})
    shifts = learn_sided_shifts(settled)
    assert shifts.get(("wnba_player_threes", "hi"), 0) < -0.05   # cool the overs
    # The under half was honest (event rate ~40% ≈ predicted) → no shift.
    assert ("wnba_player_threes", "lo") not in shifts
    # Application picks the bucket off the probability itself.
    assert apply_sided_shift(0.62, "wnba_player_threes", shifts) < 0.62
    assert apply_sided_shift(0.40, "wnba_player_threes", shifts) == 0.40


# ------------------------------------------------------ minutes accountability
def test_minutes_track_learns_a_bounded_correction():
    track = []
    for _ in range(40):                          # projected 30, played 26.5
        track = record_pair(track, 30.0, 26.5)
    rep = minutes_report(track)
    assert rep["n"] == 40 and rep["bias"] == 3.5
    assert rep["correction"] == -2.5             # clamped to the max nudge
    # Below sample → report yes, correction no.
    thin = minutes_report([{"proj": 30, "actual": 25}] * 10)
    assert thin["correction"] == 0.0 and thin["bias"] == 5.0
    # DNPs and junk never enter the track.
    assert record_pair([], 30.0, 0.0) == []
    assert record_pair([], None, 25.0) == []


def test_minutes_correction_flows_into_the_projection():
    from niches.basketball.thesis import build_game_angles
    from tests.niches.basketball.test_thesis_v2_integration import (_GAME,
                                                                    _ctx)
    ctx = _ctx()
    base = build_game_angles(_GAME, ctx)
    ctx["minutes_correction"] = -2.0
    corrected = build_game_angles(_GAME, ctx)
    b = next(a for a in base if a.market_type == "wnba_player_points")
    c = next(a for a in corrected
             if a.player == b.player and a.market_type == b.market_type)
    assert c.evidence["minutes_correction"] == -2.0
    assert c.evidence["projected_minutes"] < b.evidence["projected_minutes"]
