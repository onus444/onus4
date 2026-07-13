"""Sprint 11 §6: the market_decisions.origin column. Existing decisions default
to 'scheduled'; the column is nullable-safe; new decisions carry their origin."""

import sqlite3

from store.migrations import MEMORY
from store.market_memory import MarketMemory


def _pre_origin_conn():
    """A memory DB migrated only through 15 (before origin landed)."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # Run migrations 1..15 only, then stamp them so 16 sees them as pending.
    for version, name, fn in sorted(MEMORY._migrations, key=lambda m: m[0]):
        if version >= 16:
            break
        fn(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS schema_versions (version INTEGER "
                 "PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT)")
    conn.executemany("INSERT INTO schema_versions (version, name) VALUES (?, ?)",
                     [(v, n) for v, n, _ in sorted(MEMORY._migrations,
                                                   key=lambda m: m[0])
                      if v < 16])
    conn.commit()
    return conn


def test_existing_decisions_default_to_scheduled():
    conn = _pre_origin_conn()
    # An existing decision row written before the origin column existed.
    conn.execute(
        "INSERT INTO market_decisions (market_id, niche, decided_at, direction, "
        "probability, confidence, confidence_components_json) "
        "VALUES ('M1','chess','2026-06-01T00:00:00Z','YES',0.6,0.4,'{}')")
    conn.commit()

    # Migration 16 adds origin DEFAULT 'scheduled' (17 — Sprint 12, 18 — Sprint
    # 13 niche_status, 19 — data sources consulted, 20 — bullet reasoning,
    # 21 — startup settlement step, 22 — subject_ratings, 23 — mlb_players,
    # 24 — mlb_players external ids, 25 — api_credit_usage, 26 — mlb batting,
    # 27 — mlb_ticker_patterns, 28 — mlb_matchup_history, 29 — mlb_thesis_ledger,
    # 30 — mlb_thesis_evidence, 31 — mlb_thesis_training_features,
    # 32 — mlb_thesis_bet_outcome, 33 — mlb_angle_rejections,
    # 34 — output_feed_angles, 35 — output_feed_market_verdict,
    # 36 — mlb_thesis_projection, 37 — output_feed_results,
    # 38 — mlb_thesis_closing_line, 39 — output_feed_angle_staging).
    applied = MEMORY.ensure_schema(conn)
    assert applied == 30

    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_decisions)")}
    assert "origin" in cols
    row = conn.execute("SELECT origin FROM market_decisions WHERE market_id='M1'"
                       ).fetchone()
    assert row["origin"] == "scheduled"


def test_new_decision_records_origin(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    mem.record_decision(market_id="M2", niche="chess", direction="YES",
                        probability=0.7, confidence=0.5, origin="startup_ritual")
    decision = mem.get_latest_decision("M2")
    assert decision["origin"] == "startup_ritual"
    mem.close()


def test_origin_defaults_to_scheduled_when_unset(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    mem.record_decision(market_id="M3", niche="chess", direction="NO",
                        probability=0.3, confidence=0.5)
    assert mem.get_latest_decision("M3")["origin"] == "scheduled"
    mem.close()
