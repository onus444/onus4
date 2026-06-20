"""Memory maintenance — scoped resets that span bounded contexts.

Single responsibility: wipe a niche's remembered data in one auditable
operation. Clearing what the system has learned about a niche (so corrupted or
stale team/subject memory can be reset without nuking the whole database, or
every other niche) is an operator task that deliberately crosses several
table-families, so it lives in its own repository rather than leaking
cross-context deletes into any single bounded-context repo.

Two scopes, smallest blast radius first:

* ``learned`` (default) — the soft, regenerable memory that could be "remembering
  wrong": the online per-subject ratings, batch learnings, the AI-research and
  web-search caches. The immutable ledger, decisions/track-record, and discovered
  markets are untouched, so this is safe to run anytime the team memory looks off.
* ``all`` — everything in ``learned`` PLUS the model calibration history
  (``model_predictions_settled``) and series classifications. A fuller reset of
  what the niche has concluded, short of deleting the markets themselves.

Every delete is niche-scoped (``WHERE niche = ?``) and the operation reports how
many rows it removed per table, so a reset is transparent and never silent.
"""

from __future__ import annotations

# Tables wiped per scope, in dependency-free order. Each MUST have a `niche`
# column (verified against store/migrations.py). web_search_usage is omitted on
# purpose — it keys on (purpose, scope_key), carries no niche, and is a transient
# rate-limit ledger that ages out on its own.
_LEARNED_TABLES = (
    "subject_ratings",
    "market_learnings",
    "ai_research_cache",
    "web_search_cache",
    "web_search_calls",
)
_ALL_EXTRA_TABLES = (
    "model_predictions_settled",
    "series_classifications",
)

# Every niche-scoped memory table cleared by a HARD purge (a full fresh start for
# one niche), paired with the column that carries the niche. This is the union of
# the learned/all tables PLUS the runtime tables a normal reset deliberately
# preserves (discovered markets, predictions, the decision track record,
# capabilities, pending/historical data requests, rotations, suggestions).
# ``audited_markets`` has no niche column and is handled separately (by the
# niche's market ids). Order is dependency-free; discovered_markets is cleared
# last so the market-id subquery for audited_markets still resolves.
_HARD_TABLES = (
    ("market_predictions", "niche"),
    ("market_decisions", "niche"),
    ("model_predictions_settled", "niche"),
    ("subject_ratings", "niche"),
    ("market_learnings", "niche"),
    ("series_classifications", "niche"),
    ("ai_research_cache", "niche"),
    ("web_search_cache", "niche"),
    ("web_search_calls", "niche"),
    ("capabilities", "niche"),
    ("capability_pending", "niche"),
    ("pending_data_requests", "niche"),
    ("ai_data_requests", "niche"),
    ("portfolio_rotations", "niche"),
    ("improvement_suggestions", "affected_niche"),
)

SCOPES = ("learned", "all")


# Every niche-scoped memory table, for the read-only inspector. Maps the table
# to the human label shown in the summary. Public so the read-only dashboard can
# render the same inventory without duplicating the list.
NICHE_MEMORY_TABLES = {
    "subject_ratings": "per-subject ratings",
    "market_learnings": "batch learnings",
    "model_predictions_settled": "calibration history",
    "ai_research_cache": "AI research cache",
    "web_search_cache": "web-search cache",
    "web_search_calls": "web-search calls",
    "series_classifications": "series classifications",
    "discovered_markets": "discovered markets",
}


class MemoryMaintenanceRepo:
    """Cross-context maintenance operations on the market-memory database."""

    def __init__(self, db) -> None:
        self._db = db

    # --------------------------------------------------------------- inspect
    def summarize_niche_memory(self, niche: str) -> dict:
        """Read-only snapshot of what the database remembers for ``niche``:
        a per-table row count plus the strongest learned per-subject ratings.
        Lets an operator SEE the memory before deciding to wipe it."""
        counts: dict[str, int] = {}
        for table in NICHE_MEMORY_TABLES:
            try:
                rows = self._db.query(
                    f"SELECT COUNT(*) AS c FROM {table} WHERE niche = ?",
                    (niche,))
                counts[table] = int(rows[0]["c"]) if rows else 0
            except Exception:  # noqa: BLE001 — a missing table reads as 0
                counts[table] = 0
        try:
            top = self._db.query(
                "SELECT subject, market_type, rating, n FROM subject_ratings "
                "WHERE niche = ? ORDER BY ABS(rating) DESC, n DESC LIMIT 10",
                (niche,))
            top_subjects = [dict(r) for r in top]
        except Exception:  # noqa: BLE001
            top_subjects = []
        return {"niche": niche, "counts": counts,
                "labels": dict(NICHE_MEMORY_TABLES),
                "top_subject_ratings": top_subjects}

    def reset_niche_memory(self, niche: str, scope: str = "learned") -> dict:
        """Delete a niche's remembered data and return ``{table: rows_deleted}``.

        ``scope`` is ``'learned'`` (regenerable memory + caches) or ``'all'``
        (also calibration history + series classifications). Raises ValueError on
        an unknown scope or empty niche so a typo can never silently wipe nothing
        — or the wrong thing."""
        if not niche:
            raise ValueError("niche is required")
        if scope not in SCOPES:
            raise ValueError(f"unknown scope {scope!r}; expected one of {SCOPES}")
        tables = list(_LEARNED_TABLES)
        if scope == "all":
            tables += list(_ALL_EXTRA_TABLES)

        deleted: dict[str, int] = {}
        # One atomic block: a partial wipe would leave memory in a worse,
        # half-consistent state than either extreme.
        with self._db.transaction() as conn:
            for table in tables:
                cur = conn.execute(f"DELETE FROM {table} WHERE niche = ?",
                                   (niche,))
                deleted[table] = cur.rowcount if cur.rowcount and cur.rowcount > 0 \
                    else 0
        return deleted

    def purge_niche(self, niche: str) -> dict:
        """HARD reset: delete EVERY niche-scoped row in the market-memory DB so
        the niche can start completely fresh — not just learned memory but the
        discovered markets, prediction/decision track record, capabilities,
        pending/historical data requests, rotations, and the niche's improvement
        suggestions. Returns ``{table: rows_deleted}``.

        This is the memory half of an operator's full niche wipe; the ledger
        (``Ledger.purge_niche``) and any niche-specific tables (e.g. the MLB
        player/ticker stores) are cleared by their own owners — this repo only
        knows tables that carry a niche column, so it stays niche-agnostic.

        Raises ValueError on an empty niche so a typo can never wipe nothing."""
        if not niche:
            raise ValueError("niche is required")
        deleted: dict[str, int] = {}
        with self._db.transaction() as conn:
            # audited_markets has no niche column — clear it by the niche's market
            # ids BEFORE discovered_markets is emptied (the subquery needs it).
            cur = conn.execute(
                "DELETE FROM audited_markets WHERE market_id IN "
                "(SELECT market_id FROM discovered_markets WHERE niche = ?)",
                (niche,))
            deleted["audited_markets"] = max(0, cur.rowcount or 0)
            for table, column in _HARD_TABLES:
                cur = conn.execute(
                    f"DELETE FROM {table} WHERE {column} = ?", (niche,))
                deleted[table] = max(0, cur.rowcount or 0)
            # discovered_markets last (other deletes may reference its rows).
            cur = conn.execute(
                "DELETE FROM discovered_markets WHERE niche = ?", (niche,))
            deleted["discovered_markets"] = max(0, cur.rowcount or 0)
        return deleted
