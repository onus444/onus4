"""Web-search persistence: the results cache, the per-purpose rate-limit usage
log, and the per-market call visibility log (every AI search, cache hit or fresh)."""

from __future__ import annotations

import json
import time
from typing import Optional

from store.db import now_iso


class WebSearchRepo:
    def __init__(self, db) -> None:
        self._db = db

    # ----------------------------------------------------- results cache
    def get_cached_search(self, niche: str, subject: str,
                          query: str) -> Optional[list]:
        """Cached web-search results for (niche, subject, query) if fresh, else
        None."""
        key = self._search_key(niche, subject, query)
        rows = self._db.query(
            "SELECT results_json, expires_at_epoch FROM web_search_cache "
            "WHERE cache_key=? LIMIT 1", (key,))
        if not rows:
            return None
        if (rows[0]["expires_at_epoch"] or 0.0) < time.time():
            return None
        try:
            return json.loads(rows[0]["results_json"] or "[]")
        except (json.JSONDecodeError, ValueError):
            return None

    def cache_search(self, niche: str, subject: str, query: str,
                     results: list, ttl_hours: float = 24.0) -> None:
        key = self._search_key(niche, subject, query)
        self._db.execute(
            "INSERT INTO web_search_cache "
            "(cache_key, niche, subject, query, results_json, created_at, "
            "expires_at_epoch) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "results_json=excluded.results_json, created_at=excluded.created_at, "
            "expires_at_epoch=excluded.expires_at_epoch",
            (key, niche, subject, query[:300],
             json.dumps(results, default=str), now_iso(),
             time.time() + ttl_hours * 3600.0))

    @staticmethod
    def _search_key(niche: str, subject: str, query: str) -> str:
        return f"{niche}|{(subject or '').lower()}|{(query or '').lower().strip()}"

    # ----------------------------------------------------- rate limiting
    def record_web_search_usage(self, purpose: str, scope_key: str) -> None:
        self._db.execute(
            "INSERT INTO web_search_usage (purpose, scope_key, created_at_epoch) "
            "VALUES (?,?,?)", (purpose, scope_key, time.time()))

    def count_web_search_usage(self, purpose: str, scope_key: str,
                               since_epoch: float) -> int:
        rows = self._db.query(
            "SELECT COUNT(*) AS n FROM web_search_usage WHERE purpose=? AND "
            "scope_key=? AND created_at_epoch >= ?",
            (purpose, scope_key, float(since_epoch)))
        return int(rows[0]["n"]) if rows else 0

    # ----------------------------------------------- per-market visibility
    def record_web_search_call(self, market_id: Optional[str], niche: str,
                               query: str, purpose: str, cache_hit: bool,
                               snippet: str = "") -> None:
        self._db.execute(
            "INSERT INTO web_search_calls (market_id, niche, query, purpose, "
            "cache_hit, result_snippet, created_at_epoch) VALUES (?,?,?,?,?,?,?)",
            (market_id, niche, str(query)[:300], purpose, 1 if cache_hit else 0,
             str(snippet or "")[:200], time.time()))

    def get_web_search_calls_for_market(self, market_id: str,
                                        since_epoch: float = 0.0) -> list[dict]:
        """Web searches made for a market (newest first), optionally only those
        since ``since_epoch`` (e.g. within the latest decision window)."""
        if not market_id:
            return []
        rows = self._db.query(
            "SELECT query, purpose, cache_hit, result_snippet, created_at_epoch "
            "FROM web_search_calls WHERE market_id=? AND created_at_epoch >= ? "
            "ORDER BY created_at_epoch DESC", (market_id, float(since_epoch)))
        out = []
        for r in rows:
            d = dict(r)
            d["cache_hit"] = bool(d.get("cache_hit"))
            out.append(d)
        return out

    def get_web_search_activity(self, hours: float = 24.0) -> dict:
        """Aggregate web-search activity over the window: per-purpose call
        counts, overall cache hit rate, and unique-query count."""
        since = time.time() - hours * 3600.0
        rows = self._db.query(
            "SELECT purpose, cache_hit, query FROM web_search_calls "
            "WHERE created_at_epoch >= ?", (since,))
        by_purpose: dict[str, dict] = {}
        cache_hits = 0
        queries: set[str] = set()
        for r in rows:
            p = r["purpose"]
            slot = by_purpose.setdefault(p, {"calls": 0, "cache_hits": 0})
            slot["calls"] += 1
            if r["cache_hit"]:
                slot["cache_hits"] += 1
                cache_hits += 1
            if r["query"]:
                queries.add(str(r["query"]).lower().strip())
        total = sum(s["calls"] for s in by_purpose.values())
        return {
            "by_purpose": by_purpose,
            "total_calls": total,
            "cache_hits": cache_hits,
            "cache_hit_rate": round(cache_hits / total, 4) if total else None,
            "unique_queries": len(queries),
        }
