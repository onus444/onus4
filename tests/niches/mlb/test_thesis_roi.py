"""ROI and calibration: the money/honesty scoreboard behind the angle ledger."""

from store.market_memory import MarketMemory


def _angle(repo, *, name, mtype, side, model_prob, outcome, market_prob=None,
           bet=False):
    repo.record({"game_pk": 1, "player": name, "player_id": hash(name) % 9999,
                 "market_type": mtype, "line": 1, "threshold_mode": "at_least",
                 "side": side, "model_prob": model_prob, "baseline": 0.11,
                 "conviction": 0.1, "confidence": 0.6, "edge": 0.1,
                 "date_ct": "2026-06-25", "evidence": {}, "features": {},
                 "market_prob": market_prob,
                 "edge_vs_market": (model_prob - market_prob)
                 if market_prob else None,
                 "bet_recommended": bet})
    row = [r for r in repo.pending_for_game(1) if r["player"] == name][-1]
    repo.settle(row["id"], bool(outcome), 1.0)


def test_longshot_with_low_win_rate_can_be_positive_roi():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        # HR BACK: priced at 13% (≈ +669 odds), hits 20% of 20 bets. Win rate is
        # "bad" (20%) but the ROI is strongly POSITIVE — the longshot pays.
        for i in range(20):
            _angle(repo, name=f"Slugger{i}", mtype="player_home_run", side="YES",
                   model_prob=0.18, outcome=(1 if i < 4 else 0),
                   market_prob=0.13, bet=True)
        roi = {(r["market_type"], r["side"]): r
               for r in repo.type_roi()}[("player_home_run", "YES")]
        assert roi["win_rate"] == 0.2          # looks bad by win rate
        assert roi["roi"] > 0                   # but it MAKES money
        assert roi["recommended"] == 20
    finally:
        mem.close()


def test_negative_roi_when_overpriced():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        # Priced at 40% but only hits 20% → bleeding money.
        for i in range(20):
            _angle(repo, name=f"Bust{i}", mtype="player_hits", side="YES",
                   model_prob=0.5, outcome=(1 if i < 4 else 0), market_prob=0.40)
        roi = repo.type_roi()[0]
        assert roi["roi"] < 0
    finally:
        mem.close()


def test_calibration_compares_model_to_reality():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        # Model says 18%; event happens 20% → small gap, well calibrated.
        for i in range(20):
            _angle(repo, name=f"P{i}", mtype="player_home_run", side="YES",
                   model_prob=0.18, outcome=(1 if i < 4 else 0))
        cal = repo.type_calibration()[0]
        assert cal["market_type"] == "player_home_run"
        assert cal["predicted"] == 0.18 and cal["actual"] == 0.20
        assert abs(cal["gap"]) < 0.05
    finally:
        mem.close()
