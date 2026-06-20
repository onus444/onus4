"""The dashboard's one write surface: the ``dashboard_commands`` table.

The dashboard never mutates orchestrator state directly. A control click lands
here as a pending row; the orchestrator polls, validates, applies, and marks it
(see ``core/orchestrator._poll_dashboard_commands`` and
``core/dashboard_commands``). This module opens a normal read/write connection
but, by construction, touches only this one table — every other database access
in the package is read-only.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Iterator, Optional

# The set the orchestrator knows how to apply. The dashboard rejects anything
# else client-side so a typo never reaches the table. Mirrors
# ``core.dashboard_commands.COMMAND_HANDLERS`` (kept here to avoid importing the
# orchestrator side into the dashboard process).
ALLOWED_COMMANDS = {
    "toggle_niche", "set_niche_enabled", "set_llm_daily_budget", "reset_llm_cycle",
    "force_discovery", "force_prioritization", "reevaluate_market",
    "reevaluate_followed", "pause_orchestrator", "resume_orchestrator",
    "rerun_bootstrap", "reset_circuit_breaker", "reset_niche_memory",
    "purge_niche", "update_suggestion_status", "bulk_update_suggestion_status",
}


class UnknownCommand(ValueError):
    """Raised when a caller tries to submit a command the orchestrator can't
    apply — caught by the route and surfaced as a 400."""


@contextmanager
def rw_connect(path: str) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=3000")
        yield conn
    finally:
        conn.close()


def submit_command(path: str, command_type: str, params: dict,
                   issued_by: str = "dashboard") -> int:
    """Insert a pending command and return its row id. Raises ``UnknownCommand``
    for a type the orchestrator doesn't know — fail fast rather than queue a
    row that will only ever be rejected."""
    if command_type not in ALLOWED_COMMANDS:
        raise UnknownCommand(command_type)
    with rw_connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO dashboard_commands "
            "(command_type, params_json, status, issued_at, issued_by) "
            "VALUES (?,?,?,?,?)",
            (command_type, json.dumps(params or {}, default=str), "pending",
             time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), issued_by))
        conn.commit()
        return int(cur.lastrowid)


def get_command_status(path: str, command_id: int) -> Optional[dict]:
    """One command's current state — for immediate UI feedback after submit.
    None if the command (or the table — bot never ran) doesn't exist."""
    try:
        with rw_connect(path) as conn:
            rows = conn.execute(
                "SELECT * FROM dashboard_commands WHERE id = ? LIMIT 1",
                (int(command_id),)).fetchall()
    except sqlite3.OperationalError:
        return None
    return _row(rows[0]) if rows else None


def get_recent_commands(path: str, limit: int = 50) -> list[dict]:
    """Recent commands newest-first; [] if the table doesn't exist yet (the
    orchestrator creates it on first run)."""
    try:
        with rw_connect(path) as conn:
            rows = conn.execute(
                "SELECT * FROM dashboard_commands ORDER BY id DESC LIMIT ?",
                (int(max(1, limit)),)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_row(r) for r in rows]


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    try:
        d["params"] = json.loads(d.get("params_json") or "{}")
    except (json.JSONDecodeError, ValueError):
        d["params"] = {}
    return d
