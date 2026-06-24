"""Training export: flatten settled angles (features + label) into a clean table."""

import csv
import io

from niches.mlb.training_export import to_csv, training_records
from store.market_memory import MarketMemory


def _rows():
    return [
        {"outcome": 1, "actual_value": 2.0, "market_type": "player_total_bases",
         "side": "YES", "line": 1.5, "threshold_mode": "at_least",
         "model_prob": 0.61, "confidence": 0.7, "date_ct": "2026-06-23",
         "player": "Aaron Judge", "game_pk": 1,
         "features_json": '{"statcast_xslg": 0.55, "weather_hr_factor": 1.05, '
                          '"validation_flags": ["thin_enrichment:rolling"], '
                          '"market_type": "player_total_bases"}'},
        {"outcome": 0, "actual_value": 0.0, "market_type": "player_hits",
         "side": "NO", "line": 0.5, "threshold_mode": "over", "model_prob": 0.4,
         "confidence": 0.5, "date_ct": "2026-06-23", "player": "Cold Carl",
         "game_pk": 2, "features_json": '{"statcast_xba": 0.21}'},
    ]


def test_records_pair_features_with_label_and_identity():
    recs = training_records(_rows())
    assert recs[0]["outcome"] == 1 and recs[0]["actual_value"] == 2.0
    assert recs[0]["statcast_xslg"] == 0.55          # flattened feature
    assert recs[0]["weather_hr_factor"] == 1.05
    # A nested value is JSON-encoded so the table stays rectangular.
    assert recs[0]["validation_flags"] == '["thin_enrichment:rolling"]'
    # A feature key that collides with a lead column is namespaced, not lost.
    assert recs[0]["feat_market_type"] == "player_total_bases"
    assert recs[0]["market_type"] == "player_total_bases"   # identity preserved


def test_csv_is_rectangular_with_label_columns_first():
    text = to_csv(training_records(_rows()))
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    assert header[0] == "outcome" and header[1] == "actual_value"
    body = list(reader)
    # Every row has exactly as many cells as the header (missing features blank).
    assert all(len(r) == len(header) for r in body)
    assert len(body) == 2


def test_empty_export_is_empty_string():
    assert to_csv(training_records([])) == ""


def test_repo_returns_settled_rows_with_features():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        repo.record({"game_pk": 1, "player": "Aaron Judge", "player_id": 99,
                     "market_type": "player_home_run", "line": 1,
                     "threshold_mode": "at_least", "side": "YES",
                     "model_prob": 0.3, "baseline": 0.11, "conviction": 0.1,
                     "confidence": 0.7, "edge": 0.19, "date_ct": "2026-06-23",
                     "evidence": {"hr_per_pa": 0.06},
                     "features": {"statcast_barrel_pct": 0.18}})
        # Unsettled rows are excluded.
        assert repo.settled_training_rows() == []
        row = repo.pending_for_game(1)[0]
        repo.settle(row["id"], True, 1.0)
        out = repo.settled_training_rows()
        assert len(out) == 1
        recs = training_records(out)
        assert recs[0]["outcome"] == 1
        assert recs[0]["statcast_barrel_pct"] == 0.18
    finally:
        mem.close()
