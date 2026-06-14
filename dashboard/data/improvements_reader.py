"""Read-only views over the ``improvement_suggestions`` + ``audit_history``
tables (Sprint 9).

Mirrors ``memory_reader``: surgical read-only queries returning plain dicts,
defensive against a not-yet-migrated database (an older DB with no audit tables
yields empty results rather than raising). The dashboard renders these; status
changes are written through the command queue, never here.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Optional

from dashboard.data._conn import ro_connect

log = logging.getLogger(__name__)


def _q(path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    try:
        with ro_connect(path) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("improvements_reader query failed: %s", exc)
        return []


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    try:
        d["evidence_markets"] = json.loads(d.get("evidence_markets_json") or "[]")
    except (json.JSONDecodeError, ValueError):
        d["evidence_markets"] = []
    return d


# open == the actionable queue (newly surfaced + being worked).
_OPEN_STATUSES = ("open", "in_progress")


def get_suggestions(path: str, status: str = "open",
                    niche: Optional[str] = None,
                    category: Optional[str] = None,
                    min_severity: int = 1,
                    limit: int = 300) -> list[dict]:
    """Suggestions filtered + sorted by priority (severity, then resurface
    count, then recency). ``status`` is 'open' (open+in_progress), 'all', or an
    exact status. ``niche`` of 'cross' / 'cross-cutting' selects rows with no
    affected_niche."""
    where = ["severity >= ?"]
    params: list = [int(min_severity)]
    if status == "open":
        where.append("status IN ('open','in_progress')")
    elif status and status != "all":
        where.append("status = ?")
        params.append(status)
    if niche in ("cross", "cross-cutting"):
        where.append("(affected_niche IS NULL OR affected_niche = '')")
    elif niche:
        where.append("affected_niche = ?")
        params.append(niche)
    if category:
        where.append("category = ?")
        params.append(category)
    sql = ("SELECT * FROM improvement_suggestions WHERE " + " AND ".join(where)
           + " ORDER BY severity DESC, times_resurfaced DESC, last_seen_at DESC "
             "LIMIT ?")
    params.append(int(max(1, limit)))
    return [_row(r) for r in _q(path, sql, tuple(params))]


def get_suggestion(path: str, suggestion_id: str) -> Optional[dict]:
    rows = _q(path, "SELECT * FROM improvement_suggestions WHERE "
              "suggestion_id = ? LIMIT 1", (suggestion_id,))
    return _row(rows[0]) if rows else None


def get_counts(path: str) -> dict:
    """Header counts: total open, a per-severity breakdown of open ones, and the
    high-severity (4-5) open count that drives the nav badge."""
    rows = _q(path, "SELECT severity, COUNT(*) AS n FROM improvement_suggestions "
              "WHERE status IN ('open','in_progress') GROUP BY severity")
    by_sev = {s: 0 for s in range(1, 6)}
    for r in rows:
        try:
            by_sev[int(r["severity"])] = int(r["n"])
        except (TypeError, ValueError, KeyError):
            continue
    total = sum(by_sev.values())
    return {
        "open_total": total,
        "by_severity": by_sev,
        "high_severity": by_sev.get(4, 0) + by_sev.get(5, 0),
    }


def get_high_severity_count(path: str) -> int:
    """Just the open severity-4/5 count — cheap, for the nav badge on every
    page."""
    rows = _q(path, "SELECT COUNT(*) AS n FROM improvement_suggestions "
              "WHERE status IN ('open','in_progress') AND severity >= 4")
    return int(rows[0]["n"]) if rows else 0


def get_last_audit(path: str) -> Optional[dict]:
    rows = _q(path, "SELECT * FROM audit_history WHERE completed_at IS NOT NULL "
              "ORDER BY audit_id DESC LIMIT 1")
    return dict(rows[0]) if rows else None


def get_audit_history(path: str, limit: int = 20) -> list[dict]:
    rows = _q(path, "SELECT * FROM audit_history ORDER BY audit_id DESC LIMIT ?",
              (int(max(1, limit)),))
    return [dict(r) for r in rows]
