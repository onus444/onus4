"""The training-feature snapshot: every signal captured, persisted, and settled."""

import json
import types

from niches.mlb.angle_features import build_training_features, merge_staking
from store.market_memory import MarketMemory


def test_captures_raw_signals_from_every_source():
    meta = {
        "subject_player_id": 7, "matched_game_pk": 1,
        "expected_pa": 4.2, "platoon_factor": 1.08, "batter_vs_hand_ops": 0.95,
        "opp_pitcher_hr9": 1.4, "park_factor": 1.12, "weather_hr_factor": 1.05,
        "statcast_xslg": 0.55, "statcast_barrel_pct": 0.16,
        "rolling_tb_rate": 0.6, "rolling_games_sample": 15,
        "home_plate_umpire": "Dan Bellino", "regression_delta": 0.08,
        "injury_status": "Day-To-Day", "enrichment_present": ["statcast"],
    }
    pred = types.SimpleNamespace(features={"tb_per_pa": 0.5,
                                           "expected_total_bases": 1.9})
    feat = build_training_features(meta, pred)
    # Raw inputs from each source AND the model's derived values, together.
    assert feat["statcast_xslg"] == 0.55 and feat["statcast_barrel_pct"] == 0.16
    assert feat["batter_vs_hand_ops"] == 0.95
    assert feat["weather_hr_factor"] == 1.05 and feat["park_factor"] == 1.12
    assert feat["rolling_games_sample"] == 15
    assert feat["home_plate_umpire"] == "Dan Bellino"
    assert feat["regression_delta"] == 0.08 and feat["injury_status"] == "Day-To-Day"
    assert feat["tb_per_pa"] == 0.5 and feat["expected_total_bases"] == 1.9


def test_merge_staking_completes_the_vector():
    feat = {}
    merge_staking(feat, {"market_prob": 0.5, "edge_vs_market": 0.1,
                         "kelly_fraction": 0.04, "stake_units": 4.0,
                         "bet_recommended": True, "market_line": 1.5})
    assert feat["edge_vs_market"] == 0.1 and feat["stake_units"] == 4.0


def test_features_json_persisted_and_survives_settlement():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        repo.record({"game_pk": 1, "player": "Aaron Judge", "player_id": 99,
                     "market_type": "player_home_run", "line": 1,
                     "threshold_mode": "at_least", "side": "YES",
                     "model_prob": 0.3, "baseline": 0.11, "conviction": 0.1,
                     "confidence": 0.7, "edge": 0.19, "date_ct": "2026-06-23",
                     "evidence": {"hr_per_pa": 0.06},
                     "features": {"statcast_barrel_pct": 0.18,
                                  "weather_hr_factor": 1.05,
                                  "regression_delta": 0.05}})
        row = repo.pending_for_game(1)[0]
        repo.settle(row["id"], True, 1.0)
        # The full feature vector is stored verbatim next to the settled outcome.
        sample = repo.settled_sample(limit=5)
        assert sample and sample[0]["outcome"] == 1
        raw = mem._db.query(
            "SELECT features_json, outcome, actual_value FROM mlb_thesis_ledger "
            "WHERE id = ?", (row["id"],))[0]
        feats = json.loads(raw["features_json"])
        assert feats["statcast_barrel_pct"] == 0.18
        assert feats["weather_hr_factor"] == 1.05
        assert raw["outcome"] == 1 and raw["actual_value"] == 1.0
    finally:
        mem.close()
