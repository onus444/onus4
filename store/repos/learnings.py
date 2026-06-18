"""Structured learnings storage. This repo only STORES and RETRIEVES learnings;
the algorithms that derive them from settled outcomes live in the ``learning/``
package (storage stays ignorant of what a learning means)."""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from store.db import now_iso


class LearningsRepo:
    def __init__(self, db) -> None:
        self._db = db

    def add_learning(self, niche: str, learning_type: str, subject: str,
                     key: str, value: dict, confidence: float,
                     sample_size: int) -> None:
        """Store (or update) a structured learning. Keyed by
        (niche, learning_type, subject, key) so a learning sharpens in place as
        more outcomes accumulate rather than spawning duplicates."""
        now = now_iso()
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT created_at FROM market_learnings WHERE niche=? AND "
                "learning_type=? AND subject=? AND key=?",
                (niche, learning_type, subject, key)).fetchone()
            created = existing["created_at"] if existing else now
            conn.execute(
                "INSERT INTO market_learnings "
                "(niche, learning_type, subject, key, value_json, confidence, "
                "sample_size, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(niche, learning_type, subject, key) DO UPDATE SET "
                "value_json=excluded.value_json, confidence=excluded.confidence, "
                "sample_size=excluded.sample_size, updated_at=excluded.updated_at",
                (niche, learning_type, subject, key,
                 json.dumps(value, default=str), confidence, sample_size,
                 created, now))

    def get_learnings(self, niche: str,
                      subject: Optional[str] = None) -> list[dict]:
        """Retrieve learnings, optionally filtered by subject (case-insensitive
        exact match). Niches call this at prediction time to inform the model."""
        if subject:
            rows = self._db.query(
                "SELECT * FROM market_learnings WHERE niche=? AND "
                "LOWER(subject)=LOWER(?) ORDER BY updated_at DESC",
                (niche, subject))
        else:
            rows = self._db.query(
                "SELECT * FROM market_learnings WHERE niche=? "
                "ORDER BY updated_at DESC", (niche,))
        return [self._learning_row(r) for r in rows]

    @staticmethod
    def _learning_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        try:
            d["value"] = json.loads(d.get("value_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            d["value"] = {}
        return d
