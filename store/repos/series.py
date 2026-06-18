"""Series classifications: the cached match/no_match verdict per Kalshi series,
so discovery makes zero LLM calls on series it has already classified."""

from __future__ import annotations

from typing import Optional

from store.db import now_iso


class SeriesRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get_series_classification(self, series_ticker: str,
                                  niche: str) -> Optional[dict]:
        if not series_ticker:
            return None
        rows = self._db.query(
            "SELECT * FROM series_classifications WHERE series_ticker=? AND "
            "niche=? LIMIT 1", (series_ticker, niche))
        return dict(rows[0]) if rows else None

    def set_series_classification(self, series_ticker: str, niche: str,
                                  classification: str,
                                  confidence: Optional[float] = None,
                                  method: str = "", reasoning: str = "",
                                  title: str = "", category: str = "") -> None:
        """Persist (or refresh) a series classification. ``classification`` is
        'match' or 'no_match'. Keyed by (series_ticker, niche) so a series
        sharpens in place rather than duplicating."""
        if not series_ticker:
            return
        self._db.execute(
            "INSERT INTO series_classifications "
            "(series_ticker, niche, classification, confidence, method, "
            "reasoning, title, category, classified_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(series_ticker, niche) DO UPDATE SET "
            "classification=excluded.classification, "
            "confidence=excluded.confidence, method=excluded.method, "
            "reasoning=excluded.reasoning, title=excluded.title, "
            "category=excluded.category, classified_at=excluded.classified_at",
            (series_ticker, niche, classification, confidence, method,
             reasoning[:500], title[:300], category[:120], now_iso()))

    def get_classified_series(self, niche: str,
                              classification: str = "match") -> list[dict]:
        """All series classified for a niche with the given verdict."""
        rows = self._db.query(
            "SELECT * FROM series_classifications WHERE niche=? AND "
            "classification=? ORDER BY confidence DESC", (niche, classification))
        return [dict(r) for r in rows]
