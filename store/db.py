"""The shared SQLite core for the market-memory database.

Single responsibility: own the one connection, the one write lock, and the
migration run — and expose three primitives every repository builds on:
``execute`` (write), ``query`` (read), and ``transaction`` (a multi-statement
atomic block). Nothing here knows what a market, a decision, or a learning *is*;
that knowledge lives in the repositories under ``store/repos/``.

This is the piece that lets MarketMemory stop being a god object: instead of one
class owning the connection AND every table's SQL, the connection lives here and
each table-family gets its own repository sharing this single ``Database`` — so
there is exactly one writer/lock/WAL file (transactional integrity preserved)
but each concern is a separate, independently testable unit.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Iterator


def now_iso() -> str:
    """The canonical UTC timestamp every repository stamps rows with."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Database:
    """Owns the connection, the lock, and migrations for one SQLite file.

    ``migrations`` is a ``store.migrations.Migrations`` registry (or None for an
    unmanaged scratch DB). Repositories receive an instance of this and call
    ``execute`` / ``query`` / ``transaction`` — never ``sqlite3`` directly."""

    def __init__(self, path: str, migrations=None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        if migrations is not None:
            migrations.ensure_schema(self._conn)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------- primitives
    def execute(self, sql: str, params: tuple = ()) -> None:
        """A single write, committed immediately under the lock."""
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        """A read returning all rows (under the lock so it never races a write)."""
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """A multi-statement atomic block: yields the connection, commits on
        success, rolls back on error. Use for the handful of operations that
        must read-then-write or write several rows as a unit."""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
