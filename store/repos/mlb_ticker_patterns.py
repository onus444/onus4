"""Learned Kalshi player-prop ticker patterns — the durable store behind
'discover the prop ticker format once with AI, then parse it deterministically
forever'.

Kalshi's player-prop ticker layout is not known up front. The first time a prop
market under a newly matched series can't be parsed deterministically,
``MLBPropLearner`` interprets it once via the cheap discovery-tier LLM and writes
the verdict here, keyed by the series prefix: the ``market_type`` it maps to
(e.g. ``player_home_run``) and a JSON ``template`` describing where each field
(player, line) lives in the ticker/title/subtitle. Every later market in that
series is then parsed by ``MLBPropInterpreter`` with zero LLM cost, and the
knowledge survives restarts. The repo holds NO interpretation logic — just SQL.
"""

from __future__ import annotations

import json
from typing import Optional

from store.db import now_iso


class MLBTickerPatternRepo:
    def __init__(self, db) -> None:
        self._db = db

    def get(self, series_prefix: str) -> Optional[dict]:
        """The learned pattern for a series prefix, or None. ``template`` is
        decoded from JSON to a dict for the caller."""
        if not series_prefix:
            return None
        rows = self._db.query(
            "SELECT * FROM mlb_ticker_patterns WHERE series_prefix=? LIMIT 1",
            (series_prefix.upper(),))
        if not rows:
            return None
        rec = dict(rows[0])
        rec["template"] = _decode(rec.get("template_json"))
        return rec

    def all(self) -> list[dict]:
        rows = self._db.query("SELECT * FROM mlb_ticker_patterns")
        out = []
        for r in rows:
            rec = dict(r)
            rec["template"] = _decode(rec.get("template_json"))
            out.append(rec)
        return out

    def upsert(self, series_prefix: str, market_type: str,
               template: Optional[dict] = None, sample_ticker: str = "",
               sample_title: str = "", confidence: Optional[float] = None,
               method: str = "") -> None:
        """Persist (or refresh) a learned pattern, keyed by series prefix so a
        series sharpens in place rather than duplicating."""
        if not series_prefix or not market_type:
            return
        self._db.execute(
            "INSERT INTO mlb_ticker_patterns "
            "(series_prefix, market_type, template_json, sample_ticker, "
            "sample_title, confidence, method, learned_at) "
            "VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(series_prefix) DO UPDATE SET "
            "market_type=excluded.market_type, "
            "template_json=excluded.template_json, "
            "sample_ticker=excluded.sample_ticker, "
            "sample_title=excluded.sample_title, "
            "confidence=excluded.confidence, method=excluded.method, "
            "learned_at=excluded.learned_at",
            (series_prefix.upper(), market_type,
             json.dumps(template or {}, default=str),
             sample_ticker[:160], sample_title[:300], confidence, method,
             now_iso()))


    def purge_all(self) -> int:
        """Delete every learned ticker pattern. The table is MLB-only (no niche
        column), so this is the ticker-knowledge half of a full MLB wipe —
        afterwards the niche re-learns each prop series' format from scratch.
        Returns the number of rows removed."""
        n = self._db.query(
            "SELECT COUNT(*) AS c FROM mlb_ticker_patterns")[0]["c"]
        self._db.execute("DELETE FROM mlb_ticker_patterns")
        return int(n)


def _decode(raw) -> dict:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except (TypeError, ValueError):
        return {}
