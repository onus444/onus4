"""Shared SQLite connection helpers for the dashboard data layer.

``ro_connect`` opens a database read-only via the ``mode=ro`` URI so the
dashboard physically cannot write to memory/ledger tables — the only writable
handle in the whole package is ``commands.rw_connect`` (dashboard_commands only).
WAL mode (set by the orchestrator migrations) lets these read-only connections
proceed without blocking the writer or being blocked by it.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator


@contextmanager
def ro_connect(path: str) -> Iterator[sqlite3.Connection]:
    """A read-only connection with row access by name. A short busy timeout
    covers the rare moment the writer holds the (brief) WAL checkpoint lock."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=2000")
        conn.execute("PRAGMA query_only=1")
        yield conn
    finally:
        conn.close()


def rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]
