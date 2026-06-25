"""Schema migration system (Sprint 6): versioned, idempotent, never re-run.

The durability fix — the DB upgrades itself on startup instead of being deleted.
"""

import sqlite3

from store import migrations
from store.migrations import LEDGER, MEMORY


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def test_memory_migrations_apply_once():
    conn = _conn()
    n1 = MEMORY.ensure_schema(conn)
    assert n1 == 32                      # all memory migrations applied
    n2 = MEMORY.ensure_schema(conn)
    assert n2 == 0                       # nothing re-applied on a second run
    versions = {r[0] for r in conn.execute("SELECT version FROM schema_versions")}
    assert versions == {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17,
                        18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32}


def test_ledger_migrations_apply_once():
    conn = _conn()
    assert LEDGER.ensure_schema(conn) == 6
    assert LEDGER.ensure_schema(conn) == 0


def test_rename_migration_converts_esports_rows():
    # Simulate a DB upgraded only through migration 2 (pre-rename), carrying
    # legacy niche='esports' rows — ensure_schema then runs only migration 3.
    conn = _conn()
    migrations._mem_001_initial(conn)
    migrations._mem_002_following(conn)
    conn.execute("CREATE TABLE schema_versions (version INTEGER PRIMARY KEY, "
                 "name TEXT NOT NULL, applied_at TEXT)")
    conn.executemany("INSERT INTO schema_versions (version, name) VALUES (?, ?)",
                     [(1, "initial_schema"), (2, "add_following_columns")])
    conn.execute("INSERT INTO discovered_markets (market_id, niche) "
                 "VALUES ('M1', 'esports')")
    conn.execute("INSERT INTO market_predictions (market_id, niche) "
                 "VALUES ('M1', 'esports')")
    conn.commit()

    applied = MEMORY.ensure_schema(conn)
    assert applied == 30                 # migrations 3-32 were pending

    dm = conn.execute("SELECT niche FROM discovered_markets "
                      "WHERE market_id='M1'").fetchone()
    mp = conn.execute("SELECT niche FROM market_predictions "
                      "WHERE market_id='M1'").fetchone()
    assert dm["niche"] == "cs2"
    assert mp["niche"] == "cs2"


def test_rename_is_idempotent():
    # Running the rename twice doesn't corrupt already-renamed rows.
    conn = _conn()
    MEMORY.ensure_schema(conn)
    conn.execute("INSERT INTO discovered_markets (market_id, niche) "
                 "VALUES ('M2', 'cs2')")
    conn.commit()
    migrations._mem_003_rename_cs2(conn)
    row = conn.execute("SELECT niche FROM discovered_markets "
                       "WHERE market_id='M2'").fetchone()
    assert row["niche"] == "cs2"
