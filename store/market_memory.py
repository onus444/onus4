"""Market memory — the intelligence layer.

Single responsibility: remember everything the system has ever learned about
markets, and make that knowledge available for future predictions.

This is the module that turns onus4 from a stateless scanner into something
that accumulates edge: discovered markets, predictions made against them,
settled outcomes, and the *structured learnings* extracted from those outcomes
(player calibration, model bias, data-source utility). Niches read learnings at
prediction time to start from an already-better prior.

Uses SQLite — its own DB file (``memory_path``), separate from the append-only
ledger. The ledger is the immutable audit trail; memory is mutable, queryable
intelligence (markets get upserted, learnings get updated as samples grow).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Optional

from discovery.market_discovery import DiscoveredMarket

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS discovered_markets (
    market_id TEXT PRIMARY KEY,
    niche TEXT NOT NULL,
    series_ticker TEXT,
    event_ticker TEXT,
    title TEXT,
    category TEXT,
    metadata_json TEXT,
    first_seen_at TEXT,
    last_seen_at TEXT,
    closes_at TEXT,
    settled INTEGER DEFAULT 0,
    outcome_yes INTEGER,
    volume_at_discovery INTEGER,
    volume_at_close INTEGER
);
CREATE TABLE IF NOT EXISTS market_predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id TEXT NOT NULL,
    niche TEXT NOT NULL,
    predicted_at TEXT,
    model_prob REAL,
    ai_adjusted_prob REAL,
    implied_prob REAL,
    net_edge REAL,
    decision TEXT,
    pass_reason TEXT,
    outcome_correct INTEGER,
    FOREIGN KEY(market_id) REFERENCES discovered_markets(market_id)
);
CREATE TABLE IF NOT EXISTS market_learnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    niche TEXT NOT NULL,
    learning_type TEXT,
    subject TEXT,
    key TEXT,
    value_json TEXT,
    confidence REAL,
    sample_size INTEGER,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS series_classifications (
    series_ticker TEXT NOT NULL,
    niche TEXT NOT NULL,
    classification TEXT NOT NULL,   -- "match" | "no_match"
    confidence REAL,
    method TEXT,                    -- "memory" | "category" | "keyword" | "llm"
    reasoning TEXT,                 -- short human-readable rationale
    title TEXT,
    category TEXT,
    classified_at TEXT,
    PRIMARY KEY(series_ticker, niche)
);
CREATE TABLE IF NOT EXISTS ai_data_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    niche TEXT,
    market_id TEXT,
    source_name TEXT,
    request_type TEXT,
    request_params_json TEXT,
    was_useful INTEGER,
    delta_prob REAL,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sc_niche ON series_classifications(niche, classification);
CREATE INDEX IF NOT EXISTS idx_dm_niche ON discovered_markets(niche, settled);
CREATE INDEX IF NOT EXISTS idx_mp_market ON market_predictions(market_id);
CREATE INDEX IF NOT EXISTS idx_mp_niche ON market_predictions(niche);
CREATE UNIQUE INDEX IF NOT EXISTS idx_learning_unique
    ON market_learnings(niche, learning_type, subject, key);
"""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class MarketMemory:
    def __init__(self, path: str = "onus4_memory.sqlite") -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ----------------------------------------------------- discovered markets
    def upsert_market(self, market: DiscoveredMarket) -> None:
        """Insert or update a discovered market. First insert pins
        ``first_seen_at`` and ``volume_at_discovery``; subsequent calls refresh
        ``last_seen_at`` and the running ``volume_at_close`` (the latest volume
        we've observed — frozen at the value seen last before settlement)."""
        now = _now_iso()
        meta = json.dumps(market.metadata, default=str)
        with self._lock:
            existing = self._conn.execute(
                "SELECT first_seen_at FROM discovered_markets WHERE market_id=?",
                (market.market_id,)).fetchone()
            if existing is None:
                self._conn.execute(
                    "INSERT INTO discovered_markets "
                    "(market_id, niche, series_ticker, event_ticker, title, "
                    "category, metadata_json, first_seen_at, last_seen_at, "
                    "closes_at, settled, outcome_yes, volume_at_discovery, "
                    "volume_at_close) VALUES (?,?,?,?,?,?,?,?,?,?,0,NULL,?,?)",
                    (market.market_id, market.niche, market.series_ticker,
                     market.event_ticker, market.title, market.category, meta,
                     now, now, market.closes_at, market.volume, market.volume),
                )
            else:
                # Don't clobber a settled outcome on a late re-discovery.
                self._conn.execute(
                    "UPDATE discovered_markets SET niche=?, series_ticker=?, "
                    "event_ticker=?, title=?, category=?, metadata_json=?, "
                    "last_seen_at=?, closes_at=?, volume_at_close=? "
                    "WHERE market_id=?",
                    (market.niche, market.series_ticker, market.event_ticker,
                     market.title, market.category, meta, now,
                     market.closes_at, market.volume, market.market_id),
                )
            self._conn.commit()

    def get_known_markets(self, niche: str, settled: bool = False) -> list[dict]:
        """All known markets for a niche. ``settled=False`` returns only open
        ones (the common case — what to scan); ``settled=True`` returns only
        resolved ones (for learning extraction)."""
        rows = self._query(
            "SELECT * FROM discovered_markets WHERE niche=? AND settled=? "
            "ORDER BY volume_at_close DESC",
            (niche, 1 if settled else 0))
        return [self._market_row(r) for r in rows]

    def is_known(self, market_id: str) -> bool:
        return bool(self._query(
            "SELECT 1 FROM discovered_markets WHERE market_id=? LIMIT 1",
            (market_id,)))

    # ------------------------------------------------- series classifications
    # The Sprint 4 cost fix: a Kalshi *series* is classified once (cheapest
    # pass first, LLM only for the ambiguous remainder) and the verdict —
    # match OR no_match — is cached here permanently. Every subsequent
    # discovery run reads the cache and makes ZERO LLM calls.
    def get_series_classification(self, series_ticker: str,
                                  niche: str) -> Optional[dict]:
        if not series_ticker:
            return None
        rows = self._query(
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
        self._execute(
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
             reasoning[:500], title[:300], category[:120], _now_iso()))

    def get_classified_series(self, niche: str,
                              classification: str = "match") -> list[dict]:
        """All series classified for a niche with the given verdict
        ('match' by default)."""
        rows = self._query(
            "SELECT * FROM series_classifications WHERE niche=? AND "
            "classification=? ORDER BY confidence DESC", (niche, classification))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ predictions
    def record_prediction(self, market_id: str, niche: str,
                          prediction_data: dict) -> None:
        """Record a prediction against a known market. ``prediction_data`` keys
        (all optional): model_prob, ai_adjusted_prob, implied_prob, net_edge,
        decision ('BET'|'PASS'), pass_reason."""
        self._execute(
            "INSERT INTO market_predictions "
            "(market_id, niche, predicted_at, model_prob, ai_adjusted_prob, "
            "implied_prob, net_edge, decision, pass_reason, outcome_correct) "
            "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
            (market_id, niche, _now_iso(),
             prediction_data.get("model_prob"),
             prediction_data.get("ai_adjusted_prob"),
             prediction_data.get("implied_prob"),
             prediction_data.get("net_edge"),
             prediction_data.get("decision"),
             prediction_data.get("pass_reason")),
        )

    def settle_market(self, market_id: str, outcome_yes: bool) -> None:
        """Mark a market settled and backfill ``outcome_correct`` for every
        prediction recorded against it. A prediction is 'correct' when the side
        it leaned (final prob >= 0.5 → YES) matches the outcome."""
        with self._lock:
            self._conn.execute(
                "UPDATE discovered_markets SET settled=1, outcome_yes=? "
                "WHERE market_id=?", (1 if outcome_yes else 0, market_id))
            preds = self._conn.execute(
                "SELECT id, model_prob, ai_adjusted_prob FROM "
                "market_predictions WHERE market_id=?", (market_id,)).fetchall()
            for p in preds:
                prob = p["ai_adjusted_prob"]
                if prob is None:
                    prob = p["model_prob"]
                if prob is None:
                    continue
                leaned_yes = prob >= 0.5
                correct = 1 if (leaned_yes == bool(outcome_yes)) else 0
                self._conn.execute(
                    "UPDATE market_predictions SET outcome_correct=? WHERE id=?",
                    (correct, p["id"]))
            self._conn.commit()

    def get_unsettled_markets(self, niche: str) -> list[dict]:
        """Markets we've predicted on but haven't settled yet. The settlement
        poller's work list."""
        rows = self._query(
            "SELECT DISTINCT d.* FROM discovered_markets d "
            "JOIN market_predictions p ON p.market_id = d.market_id "
            "WHERE d.niche=? AND d.settled=0", (niche,))
        return [self._market_row(r) for r in rows]

    # -------------------------------------------------------------- learnings
    def add_learning(self, niche: str, learning_type: str, subject: str,
                     key: str, value: dict, confidence: float,
                     sample_size: int) -> None:
        """Store (or update) a structured learning. Keyed by
        (niche, learning_type, subject, key) so a learning sharpens in place as
        more outcomes accumulate rather than spawning duplicates."""
        now = _now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT created_at FROM market_learnings WHERE niche=? AND "
                "learning_type=? AND subject=? AND key=?",
                (niche, learning_type, subject, key)).fetchone()
            created = existing["created_at"] if existing else now
            self._conn.execute(
                "INSERT INTO market_learnings "
                "(niche, learning_type, subject, key, value_json, confidence, "
                "sample_size, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(niche, learning_type, subject, key) DO UPDATE SET "
                "value_json=excluded.value_json, confidence=excluded.confidence, "
                "sample_size=excluded.sample_size, updated_at=excluded.updated_at",
                (niche, learning_type, subject, key,
                 json.dumps(value, default=str), confidence, sample_size,
                 created, now))
            self._conn.commit()

    def get_learnings(self, niche: str, subject: Optional[str] = None) -> list[dict]:
        """Retrieve learnings, optionally filtered by subject (case-insensitive
        exact match). Niches call this at prediction time to inform the model."""
        if subject:
            rows = self._query(
                "SELECT * FROM market_learnings WHERE niche=? AND "
                "LOWER(subject)=LOWER(?) ORDER BY updated_at DESC",
                (niche, subject))
        else:
            rows = self._query(
                "SELECT * FROM market_learnings WHERE niche=? "
                "ORDER BY updated_at DESC", (niche,))
        return [self._learning_row(r) for r in rows]

    # -------------------------------------------------------- AI data requests
    def record_ai_data_request(self, niche: str, market_id: str, source: str,
                               request_type: str, params: dict,
                               was_useful: bool, delta_prob: float) -> None:
        """Track what data the AI requested and whether it moved the number."""
        self._execute(
            "INSERT INTO ai_data_requests "
            "(niche, market_id, source_name, request_type, request_params_json, "
            "was_useful, delta_prob, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (niche, market_id, source, request_type,
             json.dumps(params, default=str), int(was_useful), delta_prob,
             _now_iso()))

    def get_useful_data_patterns(self, niche: str) -> list[dict]:
        """Data-request patterns that were historically useful, ranked by how
        often they helped and how much they moved predictions. The AI
        orchestrator uses this to prioritize what to fetch."""
        rows = self._query(
            "SELECT source_name, request_type, COUNT(*) AS n, "
            "SUM(was_useful) AS useful, AVG(ABS(delta_prob)) AS avg_delta "
            "FROM ai_data_requests WHERE niche=? "
            "GROUP BY source_name, request_type "
            "ORDER BY useful DESC, avg_delta DESC", (niche,))
        out = []
        for r in rows:
            n = r["n"] or 0
            useful = r["useful"] or 0
            out.append({
                "source_name": r["source_name"],
                "request_type": r["request_type"],
                "n": n,
                "useful": useful,
                "useful_rate": (useful / n) if n else 0.0,
                "avg_abs_delta": round(r["avg_delta"] or 0.0, 4),
            })
        return out

    # ----------------------------------------------------- cross-market lookup
    def get_market_history_for_subject(self, niche: str,
                                       subject: str) -> list[dict]:
        """All past SETTLED markets whose metadata mentions ``subject`` (e.g.
        every Carlsen market), with outcomes. Used for cross-market learning —
        the win rate for a player/team feeds back as a feature.

        Matches ``subject`` as a case-insensitive substring of the stored
        metadata JSON, so it catches the player wherever they appear
        (player_a, player_b, tournament, ...)."""
        if not subject:
            return []
        rows = self._query(
            "SELECT * FROM discovered_markets WHERE niche=? AND settled=1 AND "
            "LOWER(metadata_json) LIKE ?",
            (niche, f"%{subject.lower()}%"))
        return [self._market_row(r) for r in rows]

    def get_recent_calibration(self, niche: str, n: int = 20) -> dict:
        """Recent settled-prediction calibration for a niche — the compact
        signal the AI orchestrator sees so it knows whether it's been helping.

        Returns ``{n, brier, hit_rate, ai_helped, ai_hurt, samples}`` over the
        last ``n`` settled markets with a recorded prediction. Empty-safe."""
        rows = self._query(
            "SELECT d.market_id, d.outcome_yes, "
            "(SELECT model_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS model_prob, "
            "(SELECT ai_adjusted_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS ai_prob, "
            "(SELECT implied_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS implied_prob "
            "FROM discovered_markets d WHERE d.niche=? AND d.settled=1 AND "
            "d.outcome_yes IS NOT NULL ORDER BY d.last_seen_at DESC LIMIT ?",
            (niche, int(max(1, n))))
        samples: list[dict] = []
        briers: list[float] = []
        hits = 0
        ai_helped = ai_hurt = 0
        for r in rows:
            outcome = 1.0 if r["outcome_yes"] else 0.0
            final = r["ai_prob"] if r["ai_prob"] is not None else r["model_prob"]
            if final is None:
                continue
            briers.append((final - outcome) ** 2)
            if (final >= 0.5) == bool(r["outcome_yes"]):
                hits += 1
            quant = r["model_prob"]
            if quant is not None and r["ai_prob"] is not None \
                    and abs(r["ai_prob"] - quant) > 1e-9:
                # Did the AI move final closer to the realized outcome?
                if abs(r["ai_prob"] - outcome) < abs(quant - outcome):
                    ai_helped += 1
                else:
                    ai_hurt += 1
            samples.append({
                "market_id": r["market_id"],
                "model_prob": round(quant, 4) if quant is not None else None,
                "ai_prob": round(r["ai_prob"], 4) if r["ai_prob"] is not None else None,
                "implied": round(r["implied_prob"], 4)
                if r["implied_prob"] is not None else None,
                "outcome": "YES" if r["outcome_yes"] else "NO",
            })
        k = len(briers)
        return {
            "n": k,
            "brier": round(sum(briers) / k, 4) if k else None,
            "hit_rate": round(hits / k, 4) if k else None,
            "ai_helped": ai_helped,
            "ai_hurt": ai_hurt,
            "samples": samples[:10],
        }

    # ------------------------------------------------- learning extraction
    def extract_and_store_learnings(self, niche: str,
                                    min_sample: int = 5,
                                    min_confidence: float = 0.65) -> int:
        """Analyze settled outcomes and store structured learnings. Run after
        settlements. Returns the count of learnings stored/updated this pass.

        Two families of learning are generated, both grounded in realized
        outcomes (never vibes):

        1. ``player_strength`` / ``team_strength`` — per subject, the realized
           win rate vs the average market-implied probability. A large positive
           gap is a "market underprices this subject" signal that the niche
           applies as a soft prior next time.
        2. ``model_calibration`` — per tournament/series, the average signed
           error of our model probability vs realized outcome, i.e. whether we
           systematically over- or under-price that context.
        """
        stored = 0
        stored += self._learn_subject_strength(niche, min_sample, min_confidence)
        stored += self._learn_model_bias(niche, min_sample, min_confidence)
        return stored

    def _settled_with_predictions(self, niche: str) -> list[dict]:
        """Settled markets joined to their (latest) prediction — the raw input
        for learning extraction."""
        rows = self._query(
            "SELECT d.market_id, d.metadata_json, d.outcome_yes, "
            "d.series_ticker, "
            "(SELECT model_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS model_prob, "
            "(SELECT implied_prob FROM market_predictions mp "
            " WHERE mp.market_id=d.market_id ORDER BY mp.id DESC LIMIT 1) "
            "  AS implied_prob "
            "FROM discovered_markets d WHERE d.niche=? AND d.settled=1", (niche,))
        out = []
        for r in rows:
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except (json.JSONDecodeError, ValueError):
                meta = {}
            out.append({
                "market_id": r["market_id"],
                "metadata": meta,
                "outcome_yes": bool(r["outcome_yes"]),
                "series_ticker": r["series_ticker"] or "",
                "model_prob": r["model_prob"],
                "implied_prob": r["implied_prob"],
            })
        return out

    def _learn_subject_strength(self, niche: str, min_sample: int,
                                min_confidence: float) -> int:
        settled = self._settled_with_predictions(niche)
        # Bucket outcomes by subject. The "subject" of a YES outcome is the
        # primary participant the market is about (player_a / team_a).
        subj_field = "player_a" if niche == "chess" else "team_a"
        buckets: dict[str, list[dict]] = {}
        for s in settled:
            subj = s["metadata"].get(subj_field)
            if not subj:
                continue
            buckets.setdefault(str(subj), []).append(s)

        stored = 0
        learning_type = "player_strength" if niche == "chess" else "team_strength"
        for subject, rows in buckets.items():
            if len(rows) < min_sample:
                continue
            wins = sum(1 for r in rows if r["outcome_yes"])
            win_rate = wins / len(rows)
            implieds = [r["implied_prob"] for r in rows
                        if r["implied_prob"] is not None]
            avg_implied = sum(implieds) / len(implieds) if implieds else None
            delta = (win_rate - avg_implied) if avg_implied is not None else 0.0
            # Confidence grows with sample size, capped — a Wilson-ish proxy.
            confidence = min(0.95, 0.5 + 0.05 * len(rows))
            if confidence < min_confidence:
                continue
            self.add_learning(
                niche, learning_type, subject,
                key="market_underprices" if delta > 0 else "market_overprices",
                value={
                    "avg_true_win_rate": round(win_rate, 4),
                    "avg_implied": round(avg_implied, 4) if avg_implied is not None else None,
                    "delta": round(delta, 4),
                    "sample": len(rows),
                },
                confidence=round(confidence, 4),
                sample_size=len(rows))
            stored += 1
        return stored

    def _learn_model_bias(self, niche: str, min_sample: int,
                          min_confidence: float) -> int:
        settled = self._settled_with_predictions(niche)
        buckets: dict[str, list[dict]] = {}
        for s in settled:
            ctx = s["metadata"].get("tournament") or s["series_ticker"]
            if not ctx or s["model_prob"] is None:
                continue
            buckets.setdefault(str(ctx), []).append(s)

        stored = 0
        for ctx, rows in buckets.items():
            usable = [r for r in rows if r["model_prob"] is not None]
            if len(usable) < min_sample:
                continue
            # Signed error: model_prob − realized. Positive ⇒ we run too high.
            bias = sum(r["model_prob"] - (1.0 if r["outcome_yes"] else 0.0)
                       for r in usable) / len(usable)
            confidence = min(0.95, 0.5 + 0.05 * len(usable))
            if confidence < min_confidence:
                continue
            self.add_learning(
                niche, "model_calibration", str(ctx),
                key="favorite_overpriced" if bias > 0 else "favorite_underpriced",
                value={"avg_model_bias": round(bias, 4), "sample": len(usable)},
                confidence=round(confidence, 4),
                sample_size=len(usable))
            stored += 1
        return stored

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _market_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        try:
            d["metadata"] = json.loads(d.get("metadata_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            d["metadata"] = {}
        d["settled"] = bool(d.get("settled"))
        if d.get("outcome_yes") is not None:
            d["outcome_yes"] = bool(d["outcome_yes"])
        return d

    @staticmethod
    def _learning_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        try:
            d["value"] = json.loads(d.get("value_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            d["value"] = {}
        return d
