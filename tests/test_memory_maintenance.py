"""Scoped per-niche memory reset + the read-only inspector."""

import pytest

from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(path=":memory:")


def _seed(memory, niche="mlb"):
    """Write one row into each niche-scoped table the reset touches."""
    db = memory._db
    db.execute("INSERT INTO subject_ratings (niche, subject, market_type, "
               "rating, n, last_updated) VALUES (?,?,?,?,?,?)",
               (niche, "Colorado Rockies", "match_winner", 0.2, 3, "now"))
    db.execute("INSERT INTO market_learnings (niche, learning_type, subject, "
               "key, value_json, confidence, sample_size) "
               "VALUES (?,?,?,?,?,?,?)",
               (niche, "team_strength", "COL", "market_overprices", "{}", 0.7, 6))
    db.execute("INSERT INTO ai_research_cache (cache_key, niche, market_id, "
               "result_json, created_at, expires_at_epoch) VALUES (?,?,?,?,?,?)",
               (f"{niche}-k1", niche, f"{niche}-m1", "{}", "now", 0.0))
    db.execute("INSERT INTO web_search_cache (cache_key, niche, subject, query, "
               "results_json, created_at, expires_at_epoch) VALUES (?,?,?,?,?,?,?)",
               (f"{niche}-k2", niche, "COL", "q", "{}", "now", 0.0))
    db.execute("INSERT INTO model_predictions_settled (market_id, niche, "
               "model_name, market_type, subjects_json, predicted_prob, "
               "ai_adjusted_prob, outcome_yes, settled_at) "
               "VALUES (?,?,?,?,?,?,?,?,?)",
               (f"{niche}-m1", niche, "mlb_match_winner_v2", "match_winner",
                '["COL"]', 0.4, None, 0, "now"))


def test_reset_learned_scope_clears_soft_memory_keeps_calibration():
    memory = _mem()
    _seed(memory)
    deleted = memory.maintenance.reset_niche_memory("mlb", "learned")
    assert deleted["subject_ratings"] == 1
    assert deleted["market_learnings"] == 1
    assert deleted["ai_research_cache"] == 1
    assert deleted["web_search_cache"] == 1
    # 'learned' must NOT touch calibration history.
    assert "model_predictions_settled" not in deleted
    rows = memory._db.query(
        "SELECT COUNT(*) AS c FROM model_predictions_settled WHERE niche='mlb'")
    assert rows[0]["c"] == 1


def test_reset_all_scope_also_clears_calibration():
    memory = _mem()
    _seed(memory)
    deleted = memory.maintenance.reset_niche_memory("mlb", "all")
    assert deleted["model_predictions_settled"] == 1
    rows = memory._db.query(
        "SELECT COUNT(*) AS c FROM subject_ratings WHERE niche='mlb'")
    assert rows[0]["c"] == 0


def test_reset_is_scoped_to_one_niche():
    memory = _mem()
    _seed(memory, "mlb")
    _seed(memory, "chess")
    memory.maintenance.reset_niche_memory("mlb", "all")
    rows = memory._db.query(
        "SELECT COUNT(*) AS c FROM subject_ratings WHERE niche='chess'")
    assert rows[0]["c"] == 1   # chess memory untouched


def test_unknown_scope_and_empty_niche_raise():
    memory = _mem()
    with pytest.raises(ValueError):
        memory.maintenance.reset_niche_memory("mlb", "everything")
    with pytest.raises(ValueError):
        memory.maintenance.reset_niche_memory("", "learned")


def test_inspector_reports_counts_and_top_ratings():
    memory = _mem()
    _seed(memory)
    summary = memory.maintenance.summarize_niche_memory("mlb")
    assert summary["counts"]["subject_ratings"] == 1
    assert summary["counts"]["market_learnings"] == 1
    assert summary["top_subject_ratings"][0]["subject"] == "Colorado Rockies"
