"""Batch learning buckets use canonical MLB team names."""

from learning.extraction import LearningExtractor
from store.db import Database
from store.migrations import MEMORY as MEMORY_MIGRATIONS
from store.repos.learnings import LearningsRepo


def _extractor():
    db = Database(":memory:", MEMORY_MIGRATIONS)
    learnings = LearningsRepo(db)
    return LearningExtractor(db, learnings), db


def _seed_settled_mlb(db, team_code: str, outcome_yes: bool, implied: float,
                      suffix: str):
    mid = f"KXMLBGAME-TEST-{team_code}-{suffix}"
    meta = {"market_type": "match_winner", "team_a": team_code,
            "subject_team": team_code}
    import json
    db.execute(
        "INSERT INTO discovered_markets "
        "(market_id, niche, title, metadata_json, settled, outcome_yes, "
        " last_seen_at) VALUES (?,?,?,?,?,?,?)",
        (mid, "mlb", "test", json.dumps(meta), 1, int(outcome_yes), "now"))
    db.execute(
        "INSERT INTO market_predictions "
        "(market_id, niche, model_prob, implied_prob, predicted_at) "
        "VALUES (?,?,?,?,?)",
        (mid, "mlb", 0.4, implied, "now"))


def test_mlb_team_strength_buckets_by_canonical_name():
    ext, db = _extractor()
    # Six COL-ticker markets — bucket key must be "Colorado Rockies", not "COL".
    for i in range(6):
        _seed_settled_mlb(db, "COL", outcome_yes=False, implied=0.45, suffix=str(i))
    stored = ext.extract_and_store("mlb", min_sample=5, min_confidence=0.5)
    assert stored >= 1
    rows = db.query(
        "SELECT subject FROM market_learnings WHERE niche='mlb' "
        "AND learning_type='team_strength'")
    assert rows
    assert rows[0]["subject"] == "Colorado Rockies"
