"""Capabilities: what the system can do (resolver built, history backfilled,
source configured), which markets are waiting on a capability that isn't online
yet, and the most-recent registration per niche. One bounded context — the
system's self-knowledge of its own abilities."""

from __future__ import annotations

from typing import Optional

from store.db import now_iso


class CapabilitiesRepo:
    def __init__(self, db) -> None:
        self._db = db

    def mark_capability_added(self, name: str, niche: str) -> None:
        """Record that a capability is now online (resolver built, history
        backfilled, source configured)."""
        self._db.execute(
            "INSERT INTO capabilities (name, niche, added_at) VALUES (?,?,?) "
            "ON CONFLICT(name, niche) DO UPDATE SET added_at=excluded.added_at",
            (name, niche, now_iso()))

    def has_capability(self, name: str, niche: str) -> bool:
        return bool(self._db.query(
            "SELECT 1 FROM capabilities WHERE name=? AND niche=? LIMIT 1",
            (name, niche)))

    def mark_capability_pending(self, name: str, niche: str,
                                market_id: str) -> None:
        """Register that ``market_id`` wanted a capability we don't have yet, so
        we can re-predict it when the capability comes online."""
        self._db.execute(
            "INSERT INTO capability_pending (name, niche, market_id, "
            "requested_at, resolved) VALUES (?,?,?,?,0) "
            "ON CONFLICT(name, niche, market_id) DO NOTHING",
            (name, niche, market_id, now_iso()))

    def get_pending_capability_markets(self, name: str, niche: str
                                       ) -> list[str]:
        rows = self._db.query(
            "SELECT market_id FROM capability_pending WHERE name=? AND niche=? "
            "AND COALESCE(resolved,0)=0", (name, niche))
        return [r["market_id"] for r in rows]

    def resolve_capability_pending(self, name: str, niche: str) -> None:
        self._db.execute(
            "UPDATE capability_pending SET resolved=1 WHERE name=? AND niche=?",
            (name, niche))

    def list_capabilities_added(self) -> list[str]:
        """Every capability marked online (``name (niche)``) — the census's
        'capabilities_marked_added' inventory line."""
        rows = self._db.query(
            "SELECT name, niche FROM capabilities ORDER BY added_at DESC")
        return [f"{r['name']} ({r['niche']})" for r in rows]

    def get_most_recent_capability(self, niche: str) -> Optional[dict]:
        """The most recently registered capability for a niche:
        ``{name, niche, registered_at}`` or None. The auditor uses
        ``registered_at`` as a lower bound on the predictions it samples."""
        rows = self._db.query(
            "SELECT name, niche, added_at FROM capabilities WHERE niche=? "
            "ORDER BY added_at DESC LIMIT 1", (niche,))
        if not rows:
            return None
        return {"name": rows[0]["name"], "niche": rows[0]["niche"],
                "registered_at": rows[0]["added_at"]}
