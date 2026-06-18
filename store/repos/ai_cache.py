"""AI research cache: the TTL'd store of completed AI research keyed by an
opaque cache key (niche + market + signature). One bounded context — don't pay
twice for the same reasoning inside the freshness window."""

from __future__ import annotations

import json
import time
from typing import Optional

from store.db import now_iso


class AIResearchCacheRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_cached_ai_research(self, cache_key, max_age_hours: float = 6.0
                               ) -> Optional[dict]:
        """Return cached AI research for ``cache_key`` if still fresh, with an
        ``age_hours`` field added. None if missing/stale."""
        key = self._ai_cache_key(cache_key)
        rows = self._db.query(
            "SELECT result_json, created_at, expires_at_epoch FROM "
            "ai_research_cache WHERE cache_key=? LIMIT 1", (key,))
        if not rows:
            return None
        row = rows[0]
        now = time.time()
        if (row["expires_at_epoch"] or 0.0) < now:
            return None
        try:
            result = json.loads(row["result_json"] or "{}")
        except (json.JSONDecodeError, ValueError):
            return None
        age_h = 0.0
        try:
            created = time.mktime(time.strptime(row["created_at"],
                                                "%Y-%m-%dT%H:%M:%SZ"))
            age_h = max(0.0, (now - (created - time.timezone)) / 3600.0)
        except (ValueError, TypeError):
            age_h = 0.0
        result = dict(result)
        result["age_hours"] = round(age_h, 2)
        return result

    def set_cached_ai_research(self, cache_key, result: dict,
                              ttl_hours: float = 6.0) -> None:
        key = self._ai_cache_key(cache_key)
        niche = market_id = ""
        if isinstance(cache_key, (list, tuple)) and cache_key:
            niche = str(cache_key[0])
            if len(cache_key) > 1:
                market_id = str(cache_key[1])
        self._db.execute(
            "INSERT INTO ai_research_cache "
            "(cache_key, niche, market_id, result_json, created_at, "
            "expires_at_epoch) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET result_json=excluded.result_json, "
            "created_at=excluded.created_at, "
            "expires_at_epoch=excluded.expires_at_epoch",
            (key, niche, market_id, json.dumps(result, default=str), now_iso(),
             time.time() + ttl_hours * 3600.0))

    @staticmethod
    def _ai_cache_key(cache_key) -> str:
        if isinstance(cache_key, (list, tuple)):
            return "|".join(str(p) for p in cache_key)
        return str(cache_key)
