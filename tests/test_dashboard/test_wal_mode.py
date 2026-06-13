"""Both databases must report journal_mode=wal after migration so the dashboard
can read concurrently with the orchestrator's writes (Sprint 8 §1b)."""

import sqlite3

from store.ledger import Ledger
from store.market_memory import MarketMemory


def _journal_mode(path: str) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
    finally:
        conn.close()


def test_memory_database_is_wal(tmp_path):
    path = str(tmp_path / "m.sqlite")
    MarketMemory(path).close()
    assert _journal_mode(path) == "wal"


def test_ledger_database_is_wal(tmp_path):
    path = str(tmp_path / "l.sqlite")
    Ledger(path).close()
    assert _journal_mode(path) == "wal"


def test_readonly_reader_sees_wal_and_concurrent_writes(tmp_path):
    """A read-only handle reads a WAL database while a writer holds it open."""
    from dashboard.data._conn import ro_connect
    path = str(tmp_path / "m.sqlite")
    writer = MarketMemory(path)              # stays open (like the orchestrator)
    writer.set_system_state("k", {"v": 1})
    with ro_connect(path) as ro:
        assert ro.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert ro.execute("SELECT COUNT(*) FROM system_state").fetchone()[0] == 1
    writer.set_system_state("k2", {"v": 2})  # a write after the RO read
    with ro_connect(path) as ro:
        assert ro.execute("SELECT COUNT(*) FROM system_state").fetchone()[0] == 2
    writer.close()
