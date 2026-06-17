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
from store.migrations import MEMORY as MEMORY_MIGRATIONS

log = logging.getLogger(__name__)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class MarketMemory:
    def __init__(self, path: str = "onus4_memory.sqlite") -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        # Versioned, idempotent migrations replace the old _SCHEMA + ad-hoc
        # _migrate(): the DB upgrades itself on startup and is never deleted.
        MEMORY_MIGRATIONS.ensure_schema(self._conn)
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

    # ----------------------------------------------- prioritization tracking
    # Sprint 5: every discovered market gets a priority score each cycle. Only
    # the top-N per niche are predicted on (and "followed"); the rest are
    # tracked here — score + reason — so the system can explain why it ignored
    # them and revisit when conditions change.
    def record_priority(self, market_id: str, niche: str, score: float,
                        rank: int, reason: str, predicted: bool) -> None:
        """Persist a market's priority for this cycle. ``predicted`` markets
        are marked followed; tracked-but-not-predicted ones are not."""
        self._execute(
            "UPDATE discovered_markets SET priority_score=?, priority_rank=?, "
            "priority_reason=?, priority_at=? WHERE market_id=?",
            (round(float(score), 4), int(rank), str(reason)[:300], _now_iso(),
             market_id))
        if predicted:
            self.mark_following(market_id, niche,
                                f"prioritized rank {rank} (score {score:.2f})")

    def get_tracked_markets(self, niche: str) -> list[dict]:
        """Markets scored this cycle but NOT followed — the 'seen but not
        predicted on' list, richest priority first."""
        rows = self._query(
            "SELECT * FROM discovered_markets WHERE niche=? AND settled=0 AND "
            "priority_score IS NOT NULL AND COALESCE(following,0)=0 "
            "ORDER BY priority_score DESC", (niche,))
        return [self._market_row(r) for r in rows]

    # ----------------------------------------------------- pause / resume
    # Sprint 5: a "followed" market is one the bot is actively paying attention
    # to (it made the top-N cut and got a real prediction). Persisting this lets
    # a restart pick up exactly where it left off.
    def mark_following(self, market_id: str, niche: str, reason: str) -> None:
        self._execute(
            "UPDATE discovered_markets SET following=1, follow_reason=?, "
            "follow_at=? WHERE market_id=?",
            (str(reason)[:300], _now_iso(), market_id))

    def get_followed_markets(self, niche: str) -> list[dict]:
        """All currently-followed (and not-yet-settled) markets for a niche."""
        rows = self._query(
            "SELECT * FROM discovered_markets WHERE niche=? AND "
            "COALESCE(following,0)=1 AND settled=0 "
            "ORDER BY priority_score DESC", (niche,))
        return [self._market_row(r) for r in rows]

    def mark_unfollowed(self, market_id: str, reason: str) -> None:
        """Stop following a market (settled, closed, deprioritized)."""
        self._execute(
            "UPDATE discovered_markets SET following=0, follow_reason=? "
            "WHERE market_id=?", (str(reason)[:300], market_id))

    def record_pending_data_request(self, market_id: str, data_source: str,
                                    description: str, niche: str = "") -> None:
        """Persist that the AI asked a human to acquire ``data_source`` for this
        market. De-duplicated on (market_id, data_source) while still pending so
        repeated predictions don't pile up identical requests."""
        existing = self._query(
            "SELECT id FROM pending_data_requests WHERE market_id=? AND "
            "data_source=? AND status='pending' LIMIT 1",
            (market_id, data_source))
        if existing:
            return
        self._execute(
            "INSERT INTO pending_data_requests "
            "(market_id, niche, data_source, description, status, created_at) "
            "VALUES (?,?,?,?,'pending',?)",
            (market_id, niche, data_source, str(description)[:500], _now_iso()))

    def get_pending_data_requests(self) -> list[dict]:
        """All still-pending data requests for the orchestrator to re-check on
        startup."""
        rows = self._query(
            "SELECT * FROM pending_data_requests WHERE status='pending' "
            "ORDER BY created_at")
        return [dict(r) for r in rows]

    def mark_data_request_fulfilled(self, data_source: str) -> list[dict]:
        """Mark every pending request for ``data_source`` fulfilled; return the
        rows that were just fulfilled (so the caller can re-predict them)."""
        rows = self._query(
            "SELECT * FROM pending_data_requests WHERE status='pending' AND "
            "data_source=?", (data_source,))
        self._execute(
            "UPDATE pending_data_requests SET status='fulfilled', fulfilled_at=? "
            "WHERE status='pending' AND data_source=?", (_now_iso(), data_source))
        return [dict(r) for r in rows]

    # ----------------------------------------------------- web-search cache
    def get_cached_search(self, niche: str, subject: str,
                          query: str) -> Optional[list]:
        """Return cached web-search results for (niche, subject, query) if still
        fresh, else None."""
        key = self._search_key(niche, subject, query)
        rows = self._query(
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
        self._execute(
            "INSERT INTO web_search_cache "
            "(cache_key, niche, subject, query, results_json, created_at, "
            "expires_at_epoch) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "results_json=excluded.results_json, created_at=excluded.created_at, "
            "expires_at_epoch=excluded.expires_at_epoch",
            (key, niche, subject, query[:300],
             json.dumps(results, default=str), _now_iso(),
             time.time() + ttl_hours * 3600.0))

    @staticmethod
    def _search_key(niche: str, subject: str, query: str) -> str:
        return f"{niche}|{(subject or '').lower()}|{(query or '').lower().strip()}"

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
            # Settling a market stops following it (it's resolved).
            self._conn.execute(
                "UPDATE discovered_markets SET settled=1, outcome_yes=?, "
                "following=0 WHERE market_id=?",
                (1 if outcome_yes else 0, market_id))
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

    # ============================================================ Sprint 7
    # Active learning: per-model rolling calibration + per-subject history.
    # These are what wire settled outcomes back into prediction-time
    # confidence (model gets more sure as its track record proves out) and
    # into the AI's reasoning (it sees how the quant has done on this subject).
    def record_outcome_for_calibration(
        self, market_id: str, niche: str, model_name: str, market_type: str,
        predicted_prob: float | None, ai_adjusted_prob: float | None,
        outcome_yes: bool, subjects: Optional[list] = None,
    ) -> None:
        """Store the data points needed for ``get_model_calibration`` and
        ``get_subject_history``. Called by the settlement poller after an
        outcome is recorded. Keyed by (market_id, model_name) so re-polling a
        settled market is idempotent."""
        self._execute(
            "INSERT INTO model_predictions_settled "
            "(market_id, niche, model_name, market_type, subjects_json, "
            "predicted_prob, ai_adjusted_prob, outcome_yes, settled_at) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(market_id, model_name) DO UPDATE SET "
            "predicted_prob=excluded.predicted_prob, "
            "ai_adjusted_prob=excluded.ai_adjusted_prob, "
            "outcome_yes=excluded.outcome_yes, settled_at=excluded.settled_at, "
            "subjects_json=excluded.subjects_json, market_type=excluded.market_type",
            (market_id, niche, model_name, market_type,
             json.dumps(list(subjects or []), default=str),
             predicted_prob, ai_adjusted_prob, 1 if outcome_yes else 0,
             _now_iso()))

    def get_model_calibration(
        self, niche: str, model_name: str, market_type: str,
        window: int = 100,
    ) -> tuple[Optional[float], int]:
        """Return (rolling_brier, sample_size) for the last ``window`` settled
        markets of this exact niche + model + market_type. (None, 0) if no
        samples yet. Brier = mean((predicted_prob − actual_outcome)**2)."""
        rows = self._query(
            "SELECT predicted_prob, outcome_yes FROM model_predictions_settled "
            "WHERE niche=? AND model_name=? AND market_type=? AND "
            "predicted_prob IS NOT NULL ORDER BY settled_at DESC LIMIT ?",
            (niche, model_name, market_type, int(max(1, window))))
        if not rows:
            return (None, 0)
        briers = [(float(r["predicted_prob"]) - (1.0 if r["outcome_yes"] else 0.0)) ** 2
                  for r in rows]
        return (sum(briers) / len(briers), len(briers))

    def get_subject_history(
        self, niche: str, subject: str, market_type: Optional[str] = None,
        limit: int = 20,
    ) -> list[dict]:
        """Past settled markets featuring this subject (player/team). Each row:
        {market_id, predicted_prob, outcome_yes, market_type, settled_at}."""
        if not subject:
            return []
        sql = ("SELECT market_id, predicted_prob, outcome_yes, market_type, "
               "settled_at FROM model_predictions_settled "
               "WHERE niche=? AND LOWER(subjects_json) LIKE ?")
        params: list = [niche, f"%{subject.lower()}%"]
        if market_type:
            sql += " AND market_type=?"
            params.append(market_type)
        sql += " ORDER BY settled_at DESC LIMIT ?"
        params.append(int(max(1, limit)))
        out = []
        for r in self._query(sql, tuple(params)):
            d = dict(r)
            if d.get("outcome_yes") is not None:
                d["outcome_yes"] = bool(d["outcome_yes"])
            out.append(d)
        return out

    # ----------------------------------------------- player handle crosswalk
    def get_player_handle(self, display_name: str) -> Optional[dict]:
        """Cached resolution for a display name, or None if never looked up.
        A row with handle IS NULL is a NEGATIVE cache entry (we tried and
        failed); the resolver decides when that's stale enough to retry."""
        if not display_name:
            return None
        rows = self._query(
            "SELECT * FROM player_handles WHERE LOWER(display_name)=LOWER(?) "
            "LIMIT 1", (display_name,))
        return dict(rows[0]) if rows else None

    def set_player_handle(self, display_name: str, handle: Optional[str],
                          platform: Optional[str] = None,
                          blitz_rating: Optional[int] = None,
                          rapid_rating: Optional[int] = None,
                          classical_rating: Optional[int] = None,
                          fail_count: int = 0) -> None:
        """Persist (or refresh) a resolution. ``handle=None`` writes a negative
        cache entry. Keyed by display_name so a player sharpens in place."""
        if not display_name:
            return
        self._execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count) "
            "VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET "
            "handle=excluded.handle, platform=excluded.platform, "
            "blitz_rating=excluded.blitz_rating, rapid_rating=excluded.rapid_rating, "
            "classical_rating=excluded.classical_rating, "
            "last_verified_at=excluded.last_verified_at, "
            "fail_count=excluded.fail_count",
            (display_name, handle, platform, blitz_rating, rapid_rating,
             classical_rating, _now_iso(), int(fail_count)))

    def find_titled_handle_by_fuzzy_name(self, normalized: str
                                         ) -> Optional[dict]:
        """PlayerResolver v2 step 2: find a cached TITLED player whose handle or
        display_name fuzzy-matches ``normalized`` (already lowercased, diacritic-
        stripped). Restricted to elite rows — ``is_titled=1`` OR any rating
        >= 2200 (our proxy for elite) — so a display name can never fuzzy-match a
        random low-rated handle. Returns the best resolution dict, or None.

        Matching, strongest signal first: handle == collapsed full name >
        collapsed full name is a substring of the handle/display_name >
        the handle ends with the surname > surname substring."""
        if not normalized:
            return None
        collapsed = normalized.replace(" ", "").replace(".", "")
        tokens = [t for t in normalized.replace(".", " ").split() if len(t) > 1]
        surname = tokens[-1] if tokens else collapsed
        rows = self._query(
            "SELECT * FROM player_handles WHERE handle IS NOT NULL AND "
            "(COALESCE(is_titled,0)=1 OR COALESCE(blitz_rating,0)>=2200 OR "
            "COALESCE(rapid_rating,0)>=2200 OR COALESCE(classical_rating,0)>=2200)"
            " AND (LOWER(handle)=? OR LOWER(handle) LIKE ? OR "
            "LOWER(display_name) LIKE ?)",
            (collapsed, f"%{surname}%", f"%{surname}%"))
        if not rows:
            return None

        def score(r) -> tuple:
            h = (r["handle"] or "").lower()
            dn = (r["display_name"] or "").lower().replace(" ", "")
            if collapsed and h == collapsed:
                return (0, 0)
            if collapsed and collapsed in h:
                return (1, len(h))
            if collapsed and collapsed in dn:
                return (1, len(dn))
            if surname and h.endswith(surname):
                return (2, len(h))
            return (3, len(h))

        best = min(rows, key=score)
        return {
            "handle": best["handle"],
            "platform": best["platform"],
            "blitz_rating": best["blitz_rating"],
            "rapid_rating": best["rapid_rating"],
            "classical_rating": best["classical_rating"],
            "canonical_handle": best["handle"],
        }

    def upsert_player_handle_alias(self, display_name: str, handle: str,
                                   platform: Optional[str] = None,
                                   blitz_rating: Optional[int] = None,
                                   rapid_rating: Optional[int] = None,
                                   classical_rating: Optional[int] = None,
                                   canonical_handle: Optional[str] = None,
                                   is_titled: Optional[bool] = None) -> None:
        """Record that ``display_name`` maps to a canonical ``handle`` (plus the
        ratings we resolved), so a future exact lookup of this display name is an
        instant cache hit instead of re-guessing usernames. ``canonical_handle``
        links the alias row back to the canonical row; it defaults to ``handle``.

        Stored as a positive row keyed by ``display_name`` (fail_count reset to
        0). Idempotent — sharpens in place."""
        if not display_name or not handle:
            return
        titled_val = None if is_titled is None else (1 if is_titled else 0)
        self._execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, canonical_handle, "
            "is_titled) VALUES (?,?,?,?,?,?,?,0,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET handle=excluded.handle, "
            "platform=excluded.platform, blitz_rating=excluded.blitz_rating, "
            "rapid_rating=excluded.rapid_rating, "
            "classical_rating=excluded.classical_rating, "
            "last_verified_at=excluded.last_verified_at, fail_count=0, "
            "canonical_handle=excluded.canonical_handle, "
            "is_titled=COALESCE(excluded.is_titled, player_handles.is_titled)",
            (display_name, handle, platform, blitz_rating, rapid_rating,
             classical_rating, _now_iso(), canonical_handle or handle,
             titled_val))

    def upsert_player_handle_negative_cache(self, display_name: str,
                                            fail_count: int = 1) -> None:
        """Mark ``display_name`` as 'tried, failed' so the resolver doesn't
        re-hammer a dead lookup every cycle (the retry window is enforced by the
        resolver via ``last_verified_at``). Writes a NULL-handle row with the
        given ``fail_count`` and stamps ``last_failed_at``."""
        if not display_name:
            return
        now = _now_iso()
        self._execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, last_failed_at) "
            "VALUES (?,NULL,NULL,NULL,NULL,NULL,?,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET handle=NULL, "
            "last_verified_at=excluded.last_verified_at, "
            "fail_count=excluded.fail_count, "
            "last_failed_at=excluded.last_failed_at",
            (display_name, now, int(fail_count), now))

    def search_player_handles(self, fragment: str, limit: int = 5
                              ) -> list[dict]:
        """Resolved handles whose display name contains ``fragment`` (a surname,
        say). The fallback when an exact name lookup misses but a titled-player
        with that surname is already in the crosswalk."""
        if not fragment:
            return []
        rows = self._query(
            "SELECT * FROM player_handles WHERE handle IS NOT NULL AND "
            "LOWER(display_name) LIKE ? LIMIT ?",
            (f"%{fragment.lower()}%", int(max(1, limit))))
        return [dict(r) for r in rows]

    def player_handle_count(self) -> int:
        """How many resolved (non-negative) handles we hold — used to decide
        whether the titled-player bootstrap has already run."""
        rows = self._query(
            "SELECT COUNT(*) AS n FROM player_handles WHERE handle IS NOT NULL")
        return int(rows[0]["n"]) if rows else 0

    def list_attempted_player_handles(self) -> list[str]:
        """Every handle we've already attempted — resolved OR negative-cached.
        The bootstrap auto-resume sweep diffs this against the live titled-player
        directory so it only fetches what's genuinely missing (no work repeated,
        no row re-touched). Returns the stored display_name keys (which the
        bootstrap stores == the lowercased Chess.com handle)."""
        rows = self._query("SELECT display_name FROM player_handles")
        return [r["display_name"] for r in rows]

    def upsert_player_handle(self, handle: str, stats: list[dict]) -> None:
        """Insert or replace a successful handle resolution discovered via the
        titled-player bootstrap. ``stats`` is the list of per-time-control rating
        records from ``ChessComSource.get_player_stats``.

        Marks the row ``is_titled=1`` (it came from a titled directory) and
        records ``total_games`` so the resolver's elite-credibility check has the
        stub-account discriminator it needs."""
        if not handle:
            return
        ratings = {r.get("time_control"): r.get("rating")
                   for r in (stats or []) if r.get("rating") is not None}
        total_games = sum(int(r.get("games") or 0)
                          for r in (stats or [])
                          if r.get("rating") is not None) or None
        self._execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, is_titled, "
            "total_games, canonical_handle) VALUES (?,?,?,?,?,?,?,0,1,?,?) "
            "ON CONFLICT(display_name) DO UPDATE SET handle=excluded.handle, "
            "platform=excluded.platform, blitz_rating=excluded.blitz_rating, "
            "rapid_rating=excluded.rapid_rating, "
            "classical_rating=excluded.classical_rating, "
            "last_verified_at=excluded.last_verified_at, "
            "is_titled=1, total_games=excluded.total_games, "
            "canonical_handle=excluded.canonical_handle",
            (handle, handle, "chesscom", ratings.get("blitz"),
             ratings.get("rapid"), ratings.get("classical"), _now_iso(),
             total_games, handle))

    def upsert_player_handle_failure(self, handle: str, reason: str) -> None:
        """Negative-cache a handle whose fetch failed. Stored with NULL ratings
        (so it never poses as a resolved handle) but with a real display_name
        key, so ``list_attempted_player_handles`` picks it up and the resume
        sweep skips it next startup instead of retrying a dead handle forever."""
        if not handle:
            return
        self._execute(
            "INSERT INTO player_handles "
            "(display_name, handle, platform, blitz_rating, rapid_rating, "
            "classical_rating, last_verified_at, fail_count, last_error) "
            "VALUES (?,?,?,NULL,NULL,NULL,?,1,?) "
            "ON CONFLICT(display_name) DO UPDATE SET "
            "fail_count = fail_count + 1, "
            "last_verified_at = excluded.last_verified_at, "
            "last_error = excluded.last_error",
            (handle, handle, "chesscom", _now_iso(), str(reason)[:200]))

    def get_rating_for_handle(self, handle: str) -> Optional[int]:
        """Blitz rating for a stored handle (the bootstrap keys some rows by
        handle). Used to backfill rating_at_event when TT standings omit it."""
        if not handle:
            return None
        rows = self._query(
            "SELECT blitz_rating FROM player_handles WHERE LOWER(handle)=LOWER(?) "
            "AND blitz_rating IS NOT NULL LIMIT 1", (handle,))
        return int(rows[0]["blitz_rating"]) if rows else None

    # --------------------------------------------- Titled Tuesday history
    def record_tt_event(self, event_date: str, event_type: str,
                        field_size: int, rounds: int,
                        winner_handle: Optional[str], top_3: list,
                        raw_json: str = "") -> None:
        self._execute(
            "INSERT INTO titled_tuesday_events "
            "(event_date, event_type, field_size, rounds, winner_handle, "
            "top_3_handles, raw_json) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(event_date) DO UPDATE SET event_type=excluded.event_type, "
            "field_size=excluded.field_size, rounds=excluded.rounds, "
            "winner_handle=excluded.winner_handle, "
            "top_3_handles=excluded.top_3_handles, raw_json=excluded.raw_json",
            (event_date, event_type, int(field_size or 0), int(rounds or 0),
             winner_handle, json.dumps(list(top_3 or []), default=str),
             raw_json[:200000]))

    def record_tt_results(self, event_date: str, results: list[dict]) -> None:
        """Bulk-insert per-player standings for one event. Each dict:
        {handle, rating_at_event, final_place, score}."""
        with self._lock:
            for r in results:
                self._conn.execute(
                    "INSERT INTO titled_tuesday_results "
                    "(event_date, handle, rating_at_event, final_place, score) "
                    "VALUES (?,?,?,?,?) "
                    "ON CONFLICT(event_date, handle) DO UPDATE SET "
                    "rating_at_event=excluded.rating_at_event, "
                    "final_place=excluded.final_place, score=excluded.score",
                    (event_date, str(r.get("handle", "")).lower(),
                     r.get("rating_at_event"), r.get("final_place"),
                     r.get("score")))
            self._conn.commit()

    def tt_event_count(self) -> int:
        rows = self._query("SELECT COUNT(*) AS n FROM titled_tuesday_events")
        return int(rows[0]["n"]) if rows else 0

    def has_tt_event(self, event_date: str) -> bool:
        return bool(self._query(
            "SELECT 1 FROM titled_tuesday_events WHERE event_date=? LIMIT 1",
            (event_date,)))

    def get_tt_handle_winrate(self, handle: str) -> tuple[Optional[float], int]:
        """Empirical (win_rate, n_events) for one handle across stored TT
        events. A 'win' is final_place == 1."""
        if not handle:
            return (None, 0)
        rows = self._query(
            "SELECT final_place FROM titled_tuesday_results "
            "WHERE LOWER(handle)=LOWER(?) AND final_place IS NOT NULL", (handle,))
        if not rows:
            return (None, 0)
        wins = sum(1 for r in rows if int(r["final_place"]) == 1)
        return (wins / len(rows), len(rows))

    def get_tt_rating_band_winrate(self, rating: int, band: int = 50
                                   ) -> tuple[Optional[float], int]:
        """Historical (win_rate, n_entries) of players whose rating-at-event was
        within ``band`` of ``rating``. This IS the rating-tier calibration table
        the AI kept asking for — derived from the data we've stored."""
        if rating is None:
            return (None, 0)
        rows = self._query(
            "SELECT final_place FROM titled_tuesday_results "
            "WHERE rating_at_event IS NOT NULL AND final_place IS NOT NULL "
            "AND rating_at_event BETWEEN ? AND ?",
            (int(rating) - band, int(rating) + band))
        if not rows:
            return (None, 0)
        wins = sum(1 for r in rows if int(r["final_place"]) == 1)
        return (wins / len(rows), len(rows))

    # ----------------------------------------------------- AI research cache
    def get_cached_ai_research(self, cache_key, max_age_hours: float = 6.0
                               ) -> Optional[dict]:
        """Return cached AI research for ``cache_key`` if still fresh, with an
        ``age_hours`` field added. None if missing/stale."""
        key = self._ai_cache_key(cache_key)
        rows = self._query(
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
        # Age relative to the configured window (created_at is ISO UTC).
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
        self._execute(
            "INSERT INTO ai_research_cache "
            "(cache_key, niche, market_id, result_json, created_at, "
            "expires_at_epoch) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET result_json=excluded.result_json, "
            "created_at=excluded.created_at, "
            "expires_at_epoch=excluded.expires_at_epoch",
            (key, niche, market_id, json.dumps(result, default=str), _now_iso(),
             time.time() + ttl_hours * 3600.0))

    @staticmethod
    def _ai_cache_key(cache_key) -> str:
        if isinstance(cache_key, (list, tuple)):
            return "|".join(str(p) for p in cache_key)
        return str(cache_key)

    # ------------------------------------------------------- capabilities
    def mark_capability_added(self, name: str, niche: str) -> None:
        """Record that a capability is now online (resolver built, history
        backfilled, source configured)."""
        self._execute(
            "INSERT INTO capabilities (name, niche, added_at) VALUES (?,?,?) "
            "ON CONFLICT(name, niche) DO UPDATE SET added_at=excluded.added_at",
            (name, niche, _now_iso()))

    def has_capability(self, name: str, niche: str) -> bool:
        return bool(self._query(
            "SELECT 1 FROM capabilities WHERE name=? AND niche=? LIMIT 1",
            (name, niche)))

    def mark_capability_pending(self, name: str, niche: str,
                                market_id: str) -> None:
        """Register that ``market_id`` wanted a capability we don't have yet, so
        we can re-predict it when the capability comes online."""
        self._execute(
            "INSERT INTO capability_pending (name, niche, market_id, "
            "requested_at, resolved) VALUES (?,?,?,?,0) "
            "ON CONFLICT(name, niche, market_id) DO NOTHING",
            (name, niche, market_id, _now_iso()))

    def get_pending_capability_markets(self, name: str, niche: str
                                       ) -> list[str]:
        rows = self._query(
            "SELECT market_id FROM capability_pending WHERE name=? AND niche=? "
            "AND COALESCE(resolved,0)=0", (name, niche))
        return [r["market_id"] for r in rows]

    def resolve_capability_pending(self, name: str, niche: str) -> None:
        self._execute(
            "UPDATE capability_pending SET resolved=1 WHERE name=? AND niche=?",
            (name, niche))

    # ------------------------------------------------- single-market lookup
    def get_market(self, market_id: str) -> Optional[dict]:
        """One discovered-market row by id (with parsed metadata), or None.
        Used by the dashboard-command handlers to re-evaluate a specific
        market."""
        rows = self._query(
            "SELECT * FROM discovered_markets WHERE market_id=? LIMIT 1",
            (market_id,))
        return self._market_row(rows[0]) if rows else None

    # =========================================================== Sprint 8
    # Dashboard write-back surface. The dashboard inserts into dashboard_commands
    # (see dashboard/data/commands.py); the orchestrator polls here, applies, and
    # marks each row. ``system_state`` is the orchestrator's liveness snapshot the
    # dashboard reads for the home hero. These are the ONLY mutable-from-outside
    # tables; everything else the dashboard touches is read-only.
    def get_pending_dashboard_commands(self, limit: int = 50) -> list[dict]:
        """Pending commands oldest-first — the orchestrator's work list."""
        rows = self._query(
            "SELECT * FROM dashboard_commands WHERE status='pending' "
            "ORDER BY issued_at, id LIMIT ?", (int(max(1, limit)),))
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["params"] = json.loads(d.get("params_json") or "{}")
            except (json.JSONDecodeError, ValueError):
                d["params"] = {}
            out.append(d)
        return out

    def mark_dashboard_command(self, command_id: int, status: str,
                               result_message: str = "") -> None:
        """Mark a command 'applied' | 'failed' | 'rejected' with a message and
        the time it was processed."""
        self._execute(
            "UPDATE dashboard_commands SET status=?, applied_at=?, "
            "result_message=? WHERE id=?",
            (status, _now_iso(), str(result_message)[:500], int(command_id)))

    # ----------------------------------------------------- niche status (S13)
    # The niche on/off toggle. Niche-agnostic: chess, cs2, mlb, and any future
    # niche share these three helpers. A disabled niche is skipped by the
    # scan/prioritize loop and the startup ritual's portfolio reassessment, but
    # its followed markets still settle (the settlement poller never reads this).
    def get_niche_status(self, niche: str) -> Optional[dict]:
        """One niche's toggle row, or None if the niche has never been recorded
        (the caller treats an absent row as enabled — opt-out, not opt-in)."""
        rows = self._query(
            "SELECT * FROM niche_status WHERE niche=? LIMIT 1", (niche,))
        if not rows:
            return None
        d = dict(rows[0])
        d["enabled"] = bool(d.get("enabled"))
        return d

    def list_niche_statuses(self) -> list[dict]:
        """Every recorded niche toggle row, ordered by niche name."""
        rows = self._query("SELECT * FROM niche_status ORDER BY niche")
        out = []
        for r in rows:
            d = dict(r)
            d["enabled"] = bool(d.get("enabled"))
            out.append(d)
        return out

    def set_niche_enabled(self, niche: str, enabled: bool,
                          reason: str = "", notes: str = "") -> None:
        """Enable/disable a niche, stamping the appropriate transition time and
        the operator's reason/notes. Upserts so a niche with no prior row (a
        freshly added one) is created on first toggle. ``disabled_reason`` carries
        the reason when disabling (cleared on enable); ``operator_notes`` is the
        operator's free-text note, always overwritten by the supplied value."""
        now = _now_iso()
        ts_col = "last_enabled_at" if enabled else "last_disabled_at"
        self._execute(
            f"INSERT INTO niche_status "
            f"(niche, enabled, disabled_reason, operator_notes, "
            f" last_updated_at, {ts_col}) VALUES (?,?,?,?,?,?) "
            f"ON CONFLICT(niche) DO UPDATE SET enabled=excluded.enabled, "
            f"disabled_reason=excluded.disabled_reason, "
            f"operator_notes=excluded.operator_notes, "
            f"last_updated_at=excluded.last_updated_at, "
            f"{ts_col}=excluded.{ts_col}",
            (niche, 1 if enabled else 0, "" if enabled else reason,
             notes, now, now))

    def set_system_state(self, key: str, value: dict) -> None:
        """Upsert a key→JSON system-state snapshot (e.g. the dashboard pulse)."""
        self._execute(
            "INSERT INTO system_state (key, value_json, updated_at) "
            "VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, default=str), _now_iso()))

    def get_system_state(self, key: str) -> Optional[dict]:
        rows = self._query(
            "SELECT value_json FROM system_state WHERE key=? LIMIT 1", (key,))
        if not rows:
            return None
        try:
            return json.loads(rows[0]["value_json"] or "{}")
        except (json.JSONDecodeError, ValueError):
            return None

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

    # ============================================================ Sprint 9
    # The self-improvement layer's persistence surface. The auditor (audit/)
    # writes suggestions + audit-cycle rows here; the dashboard reads them. This
    # store stays ignorant of what a Suggestion *means* — it accepts a duck-typed
    # object (any object exposing the suggestion fields) and returns plain row
    # dicts, so ``store/`` never imports ``audit/`` (SRP: the audit package can be
    # lifted out with only store + llm_budget as dependencies).
    def upsert_suggestion(self, s) -> None:
        """Insert or replace one improvement suggestion. ``s`` is duck-typed:
        any object exposing the Suggestion fields. The caller (triage) has
        already computed ``first_seen_at`` / ``last_seen_at`` / ``times_resurfaced``
        and preserved any human triage status — this is a straight write."""
        evidence = getattr(s, "evidence_markets_json", None)
        evidence_json = (evidence() if callable(evidence)
                         else json.dumps(list(getattr(s, "evidence_markets", [])),
                                         default=str))
        self._execute(
            "INSERT INTO improvement_suggestions "
            "(suggestion_id, category, severity, title, description, "
            "evidence_markets_json, evidence_summary, suggested_action, "
            "cursor_prompt_draft, affected_niche, affected_module, status, "
            "first_seen_at, last_seen_at, times_resurfaced, notes_from_human, "
            "obsoleted_reason, obsoleted_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(suggestion_id) DO UPDATE SET "
            "category=excluded.category, severity=excluded.severity, "
            "title=excluded.title, description=excluded.description, "
            "evidence_markets_json=excluded.evidence_markets_json, "
            "evidence_summary=excluded.evidence_summary, "
            "suggested_action=excluded.suggested_action, "
            "cursor_prompt_draft=excluded.cursor_prompt_draft, "
            "affected_niche=excluded.affected_niche, "
            "affected_module=excluded.affected_module, status=excluded.status, "
            "last_seen_at=excluded.last_seen_at, "
            "times_resurfaced=excluded.times_resurfaced, "
            "notes_from_human=excluded.notes_from_human, "
            "obsoleted_reason=excluded.obsoleted_reason, "
            "obsoleted_at=excluded.obsoleted_at",
            (getattr(s, "suggestion_id"), getattr(s, "category"),
             int(getattr(s, "severity", 3)), getattr(s, "title", ""),
             getattr(s, "description", ""), evidence_json,
             getattr(s, "evidence_summary", ""),
             getattr(s, "suggested_action", ""),
             getattr(s, "cursor_prompt_draft", ""),
             getattr(s, "affected_niche", None),
             getattr(s, "affected_module", None),
             getattr(s, "status", "open") or "open",
             getattr(s, "first_seen_at", "") or _now_iso(),
             getattr(s, "last_seen_at", "") or _now_iso(),
             int(getattr(s, "times_resurfaced", 0) or 0),
             getattr(s, "notes_from_human", "") or "",
             getattr(s, "obsoleted_reason", "") or "",
             getattr(s, "obsoleted_at", "") or ""))

    def get_suggestion(self, suggestion_id: str) -> Optional[dict]:
        rows = self._query(
            "SELECT * FROM improvement_suggestions WHERE suggestion_id=? LIMIT 1",
            (suggestion_id,))
        return dict(rows[0]) if rows else None

    def get_open_suggestions(self, niche: Optional[str] = None,
                             min_severity: int = 1) -> list[dict]:
        """Open suggestions, highest priority first. ``open`` here means any
        not-yet-closed status (open / in_progress) — the actionable queue."""
        sql = ("SELECT * FROM improvement_suggestions WHERE "
               "status IN ('open','in_progress') AND severity>=?")
        params: list = [int(min_severity)]
        if niche:
            sql += " AND affected_niche=?"
            params.append(niche)
        sql += (" ORDER BY severity DESC, times_resurfaced DESC, "
                "last_seen_at DESC")
        return [dict(r) for r in self._query(sql, tuple(params))]

    def mark_suggestion_status(self, suggestion_id: str, status: str,
                               note: str = "", fixed_in_commit: str = "",
                               obsoleted_by: str = "operator") -> None:
        """Apply a status transition (open / in_progress / applied / dismissed /
        obsolete). For ``obsolete`` the reason + timestamp + who-obsoleted-it
        ('auditor' | 'operator') are recorded; for other statuses a non-empty
        ``note`` is stored as the human's note. ``fixed_in_commit`` (Sprint 12) —
        a commit hash or PR URL — is stored on any transition where it's
        supplied (typically applied / obsolete)."""
        now = _now_iso()
        sets: list[str] = []
        params: list = []
        if status == "obsolete":
            sets += ["status='obsolete'", "obsoleted_reason=?", "obsoleted_at=?",
                     "obsoleted_by=?"]
            params += [str(note)[:500], now, str(obsoleted_by or "operator")[:20]]
        else:
            sets.append("status=?")
            params.append(status)
            if note:
                sets.append("notes_from_human=?")
                params.append(str(note)[:1000])
        if fixed_in_commit:
            sets.append("fixed_in_commit=?")
            params.append(str(fixed_in_commit)[:300])
        sets.append("last_seen_at=?")
        params.append(now)
        params.append(suggestion_id)
        self._execute(
            "UPDATE improvement_suggestions SET " + ", ".join(sets)
            + " WHERE suggestion_id=?", tuple(params))

    def get_audit_history(self, limit: int = 50) -> list[dict]:
        rows = self._query(
            "SELECT * FROM audit_history ORDER BY audit_id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [dict(r) for r in rows]

    def record_audit_start(self) -> int:
        """Open an audit-history row at cycle start; returns its audit_id so the
        cycle can complete (or error) the same row."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO audit_history (started_at) VALUES (?)", (_now_iso(),))
            self._conn.commit()
            return int(cur.lastrowid)

    def record_audit_complete(self, audit_id: int, sample_size: int = 0,
                              new_suggestions: int = 0, resurfaced: int = 0,
                              obsoleted: int = 0, error: str = "") -> None:
        self._execute(
            "UPDATE audit_history SET completed_at=?, sample_size=?, "
            "new_suggestions=?, resurfaced=?, obsoleted=?, error=? "
            "WHERE audit_id=?",
            (_now_iso(), int(sample_size), int(new_suggestions), int(resurfaced),
             int(obsoleted), str(error)[:500], int(audit_id)))

    def record_audited_markets(self, market_ids) -> None:
        """Stamp markets as audited 'now' so the sampler can deprioritize them
        for the next 24h."""
        now = time.time()
        ids = [str(m) for m in (market_ids or []) if m]
        if not ids:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT INTO audited_markets (market_id, audited_at_epoch) "
                "VALUES (?,?)", [(m, now) for m in ids])
            self._conn.commit()

    def recently_audited_market_ids(self, hours: float = 24.0) -> set:
        cutoff = time.time() - hours * 3600.0
        rows = self._query(
            "SELECT DISTINCT market_id FROM audited_markets "
            "WHERE audited_at_epoch >= ?", (cutoff,))
        return {r["market_id"] for r in rows}

    # ------------------------------------------------ web-search rate limiting
    def record_web_search_usage(self, purpose: str, scope_key: str) -> None:
        self._execute(
            "INSERT INTO web_search_usage (purpose, scope_key, created_at_epoch) "
            "VALUES (?,?,?)", (purpose, scope_key, time.time()))

    def count_web_search_usage(self, purpose: str, scope_key: str,
                               since_epoch: float) -> int:
        rows = self._query(
            "SELECT COUNT(*) AS n FROM web_search_usage WHERE purpose=? AND "
            "scope_key=? AND created_at_epoch >= ?",
            (purpose, scope_key, float(since_epoch)))
        return int(rows[0]["n"]) if rows else 0

    # ----------------------------------------- per-market web-search visibility
    # Sprint 10 §C3: record every AI web_search call (cache hit OR fresh) with the
    # market it was made for, so the operator can see what the AI looked up — and
    # tell "AI didn't bother" from "AI tried but budget was empty".
    def record_web_search_call(self, market_id: Optional[str], niche: str,
                               query: str, purpose: str, cache_hit: bool,
                               snippet: str = "") -> None:
        self._execute(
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
        rows = self._query(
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
        """Aggregate web-search activity over the window (Sprint 10 §C4): per-
        purpose call counts, overall cache hit rate, and unique-query count.
        Powers the AI Activity page's budget-tuning panel."""
        since = time.time() - hours * 3600.0
        rows = self._query(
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

    # ============================================================ Sprint 10
    # Track record: definitive, immutable decision snapshots. A decision is the
    # bot's official point-in-time call on a market (distinct from a rolling
    # prediction). Snapshots are never updated, only superseded by later ones on
    # the same market; the settlement poller fills in the resolution fields.
    def record_decision(
        self, market_id: str, niche: str, direction: str, probability: float,
        confidence: float, confidence_components: Optional[dict] = None,
        quant_prob: Optional[float] = None, quant_model: Optional[str] = None,
        ai_adjusted_prob: Optional[float] = None,
        ai_confidence: Optional[float] = None, ai_reasoning: Optional[str] = None,
        evidence_used: Optional[list] = None,
        web_search_calls: Optional[list] = None,
        data_wishlist: Optional[list] = None,
        market_state: Optional[dict] = None,
        origin: str = "scheduled",
        data_sources_consulted: Optional[list] = None,
    ) -> int:
        """Insert an immutable decision snapshot; returns its decision_id.

        ``origin`` (Sprint 11) records what triggered the snapshot
        ('startup_ritual' | 'scheduled' | 'rotation_trigger' | 'auditor_trigger'
        | 'manual') so the dashboard can badge a standing decision and the
        refresh cadence can treat a fresh startup decision specially.

        ``data_sources_consulted`` (Sprint 15) is the list of canonical
        ``CanonicalMeta`` dicts for the normalizers the quant model consulted —
        the provenance H9 audits for per-source degradation."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO market_decisions "
                "(market_id, niche, decided_at, direction, probability, "
                "confidence, confidence_components_json, quant_prob, quant_model, "
                "ai_adjusted_prob, ai_confidence, ai_reasoning, evidence_used_json, "
                "web_search_calls_json, data_wishlist_json, "
                "market_state_at_decision_json, origin, "
                "data_sources_consulted_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (market_id, niche, _now_iso(), direction, float(probability),
                 float(confidence),
                 json.dumps(confidence_components or {}, default=str),
                 quant_prob, quant_model, ai_adjusted_prob, ai_confidence,
                 ai_reasoning, json.dumps(list(evidence_used or []), default=str),
                 json.dumps(list(web_search_calls or []), default=str),
                 json.dumps(list(data_wishlist or []), default=str),
                 json.dumps(market_state or {}, default=str),
                 str(origin or "scheduled"),
                 json.dumps(list(data_sources_consulted or []), default=str)))
            self._conn.commit()
            return int(cur.lastrowid)

    def get_decisions_for_market(self, market_id: str) -> list[dict]:
        """All decisions ever committed for a market, newest first."""
        rows = self._query(
            "SELECT * FROM market_decisions WHERE market_id=? "
            "ORDER BY decided_at DESC, decision_id DESC", (market_id,))
        return [self._decision_row(r) for r in rows]

    def get_latest_decision(self, market_id: str) -> Optional[dict]:
        rows = self._query(
            "SELECT * FROM market_decisions WHERE market_id=? "
            "ORDER BY decided_at DESC, decision_id DESC LIMIT 1", (market_id,))
        return self._decision_row(rows[0]) if rows else None

    def resolve_decisions(self, market_id: str, outcome_yes: bool) -> list[dict]:
        """Fill the resolution fields of EVERY not-yet-resolved decision on this
        market (so the whole history — not just the latest call — joins the track
        record). Returns the rows just resolved (for the settlement embed)."""
        import math
        outcome = 1.0 if outcome_yes else 0.0
        resolved_outcome = "YES" if outcome_yes else "NO"
        with self._lock:
            rows = self._conn.execute(
                "SELECT decision_id, direction, probability FROM market_decisions "
                "WHERE market_id=? AND resolved_at IS NULL", (market_id,)
            ).fetchall()
            out = []
            now = _now_iso()
            for r in rows:
                p = min(max(float(r["probability"]), 1e-6), 1 - 1e-6)
                brier = (p - outcome) ** 2
                log_loss = -(outcome * math.log(p) + (1 - outcome) * math.log(1 - p))
                correct = 1 if (str(r["direction"]).upper() == resolved_outcome) else 0
                self._conn.execute(
                    "UPDATE market_decisions SET resolved_at=?, resolved_outcome=?, "
                    "correct=?, brier_contribution=?, log_loss_contribution=? "
                    "WHERE decision_id=?",
                    (now, resolved_outcome, correct, round(brier, 6),
                     round(log_loss, 6), r["decision_id"]))
                out.append({"decision_id": r["decision_id"],
                            "direction": r["direction"],
                            "probability": r["probability"],
                            "resolved_outcome": resolved_outcome,
                            "correct": bool(correct),
                            "brier_contribution": round(brier, 6)})
            self._conn.commit()
        return out

    def get_resolved_decisions(self, niche: Optional[str] = None,
                               limit: int = 500) -> list[dict]:
        """Resolved decisions joined to their market title + raw market_type (from
        discovered_markets metadata), newest-resolved first. Powers the
        track-record page and the auditor's H6 (decision-quality drift)."""
        sql = ("SELECT md.*, d.title, d.metadata_json FROM market_decisions md "
               "LEFT JOIN discovered_markets d ON d.market_id = md.market_id "
               "WHERE md.resolved_at IS NOT NULL")
        params: list = []
        if niche:
            sql += " AND md.niche=?"
            params.append(niche)
        sql += " ORDER BY md.resolved_at DESC LIMIT ?"
        params.append(int(max(1, limit)))
        out = []
        for r in self._query(sql, tuple(params)):
            d = self._decision_row(r)
            try:
                meta = json.loads(r["metadata_json"] or "{}")
            except (json.JSONDecodeError, ValueError):
                meta = {}
            d["title"] = r["title"]
            d["market_type"] = str(meta.get("market_type")
                                   or meta.get("match_type") or "unknown")
            out.append(d)
        return out

    def get_recent_decisions(self, niche: Optional[str] = None,
                             since_iso: Optional[str] = None,
                             limit: int = 2000) -> list[dict]:
        """Recent decisions (resolved or not), newest first. Powers the auditor's
        H9 data-source-degradation heuristic, which needs the canonical
        provenance on fresh decisions before they settle. ``decided_at`` is an
        ISO ``%Y-%m-%dT%H:%M:%SZ`` string that sorts chronologically, so a
        ``since_iso`` cutoff is a plain string comparison."""
        sql = "SELECT * FROM market_decisions"
        clauses: list[str] = []
        params: list = []
        if niche:
            clauses.append("niche=?")
            params.append(niche)
        if since_iso:
            clauses.append("decided_at >= ?")
            params.append(since_iso)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY decided_at DESC, decision_id DESC LIMIT ?"
        params.append(int(max(1, limit)))
        return [self._decision_row(r) for r in self._query(sql, tuple(params))]

    @staticmethod
    def _decision_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for raw, key in (("confidence_components_json", "confidence_components"),
                         ("evidence_used_json", "evidence_used"),
                         ("web_search_calls_json", "web_search_calls"),
                         ("data_wishlist_json", "data_wishlist"),
                         ("data_sources_consulted_json", "data_sources_consulted"),
                         ("market_state_at_decision_json", "market_state")):
            try:
                d[key] = json.loads(d.get(raw) or ("{}" if "components" in key
                                                   or "state" in key else "[]"))
            except (json.JSONDecodeError, ValueError):
                d[key] = {} if ("components" in key or "state" in key) else []
        if d.get("correct") is not None:
            d["correct"] = bool(d["correct"])
        return d

    # ---------------------------------------------------- audit sampling reads
    def get_recent_predictions(self, niche: str, lookback_hours: float = 1.0,
                               limit: int = 200) -> list[dict]:
        """Latest prediction per market in a niche within the lookback window,
        joined to its market metadata + settled outcome. The audit sampler's
        memory-side feed (the ledger supplies the AI reasoning text)."""
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                               time.gmtime(time.time() - lookback_hours * 3600.0))
        rows = self._query(
            "SELECT d.market_id, d.niche, d.title, d.metadata_json, d.settled, "
            "d.outcome_yes, mp.model_prob, mp.ai_adjusted_prob, mp.implied_prob, "
            "mp.net_edge, mp.decision, mp.pass_reason, mp.predicted_at "
            "FROM discovered_markets d JOIN market_predictions mp "
            "ON mp.id = (SELECT id FROM market_predictions p "
            "            WHERE p.market_id = d.market_id "
            "            ORDER BY p.id DESC LIMIT 1) "
            "WHERE d.niche=? AND mp.predicted_at >= ? "
            "ORDER BY mp.predicted_at DESC LIMIT ?",
            (niche, cutoff, int(max(1, limit))))
        out = []
        for r in rows:
            d = self._market_row(r)
            d["settled"] = bool(d.get("settled"))
            out.append(d)
        return out

    def count_predictions_for_subject(self, niche: str, subject: str) -> int:
        """How many predictions have touched a subject (player/team) — the
        H3 'wasted cycles on never-resolving markets' input."""
        if not subject:
            return 0
        rows = self._query(
            "SELECT COUNT(*) AS n FROM market_predictions mp "
            "JOIN discovered_markets d ON d.market_id = mp.market_id "
            "WHERE mp.niche=? AND LOWER(d.metadata_json) LIKE ?",
            (niche, f"%{subject.lower()}%"))
        return int(rows[0]["n"]) if rows else 0

    # ============================================================ Sprint 11
    # The startup ritual + portfolio-management persistence. A startup audit is
    # the record of one deliberate wake-up sequence; a capability snapshot lets
    # deltas be computed across runs; a portfolio rotation is one follow/unfollow
    # churn event (startup reassessment or mid-session displacement). The store
    # stays ignorant of what a ritual *means* — it persists plain dicts/values.
    def save_startup_audit(self, record) -> int:
        """Persist a StartupAuditRecord (duck-typed: any object exposing the
        startup-audit fields). Returns the new startup_id and stamps it on the
        record so the caller can associate snapshots/decisions with it."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO startup_audits "
                "(started_at, completed_at, duration_seconds, "
                "step_1_capabilities_json, step_2_data_sources_json, "
                "step_3_portfolio_json, step_4_decisions_json, "
                "step_5_audit_prime_json, process_pid, notes) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (getattr(record, "started_at", "") or _now_iso(),
                 getattr(record, "completed_at", None),
                 getattr(record, "duration_seconds", None),
                 json.dumps(getattr(record, "step_1_capabilities", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_2_data_sources", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_3_portfolio", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_4_decisions", {}) or {},
                            default=str),
                 json.dumps(getattr(record, "step_5_audit_prime", {}) or {},
                            default=str),
                 getattr(record, "process_pid", None),
                 getattr(record, "notes", "") or ""))
            self._conn.commit()
            startup_id = int(cur.lastrowid)
        try:
            record.startup_id = startup_id
        except Exception:  # noqa: BLE001 — record may be read-only; best-effort
            pass
        return startup_id

    @staticmethod
    def _startup_audit_row(r: sqlite3.Row) -> dict:
        d = dict(r)
        for raw, key in (("step_1_capabilities_json", "step_1_capabilities"),
                         ("step_2_data_sources_json", "step_2_data_sources"),
                         ("step_3_portfolio_json", "step_3_portfolio"),
                         ("step_4_decisions_json", "step_4_decisions"),
                         ("step_5_audit_prime_json", "step_5_audit_prime")):
            try:
                d[key] = json.loads(d.get(raw) or "{}")
            except (json.JSONDecodeError, ValueError):
                d[key] = {}
        return d

    def get_startup_audits(self, limit: int = 50) -> list[dict]:
        """Every startup ritual the bot has run, newest first."""
        rows = self._query(
            "SELECT * FROM startup_audits ORDER BY startup_id DESC LIMIT ?",
            (int(max(1, limit)),))
        return [self._startup_audit_row(r) for r in rows]

    def get_startup_audit(self, startup_id: int) -> Optional[dict]:
        rows = self._query(
            "SELECT * FROM startup_audits WHERE startup_id=? LIMIT 1",
            (int(startup_id),))
        return self._startup_audit_row(rows[0]) if rows else None

    def get_latest_startup_audit(self) -> Optional[dict]:
        rows = self._query(
            "SELECT * FROM startup_audits ORDER BY startup_id DESC LIMIT 1")
        return self._startup_audit_row(rows[0]) if rows else None

    def save_capability_snapshot(self, snapshot: dict,
                                 associated_startup_id: Optional[int] = None,
                                 associated_shutdown_id: Optional[int] = None
                                 ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO capability_snapshots "
                "(taken_at, snapshot_json, associated_startup_id, "
                "associated_shutdown_id) VALUES (?,?,?,?)",
                (_now_iso(), json.dumps(snapshot or {}, default=str),
                 associated_startup_id, associated_shutdown_id))
            self._conn.commit()
            return int(cur.lastrowid)

    def get_last_shutdown_capability_snapshot(self) -> Optional[dict]:
        """The most recent capability snapshot, whatever stamped it (start or
        shutdown). The startup census diffs against this to find deltas — None
        on the very first run (no prior snapshot)."""
        rows = self._query(
            "SELECT snapshot_json FROM capability_snapshots "
            "ORDER BY snapshot_id DESC LIMIT 1")
        if not rows:
            return None
        try:
            return json.loads(rows[0]["snapshot_json"] or "{}")
        except (json.JSONDecodeError, ValueError):
            return None

    def list_capabilities_added(self) -> list[str]:
        """Every capability marked online (``name (niche)``) — the census's
        'capabilities_marked_added' inventory line."""
        rows = self._query(
            "SELECT name, niche FROM capabilities ORDER BY added_at DESC")
        return [f"{r['name']} ({r['niche']})" for r in rows]

    def record_portfolio_rotation(self, niche: str,
                                  dropped_market_id: Optional[str],
                                  dropped_market_score: Optional[float],
                                  added_market_id: Optional[str],
                                  added_market_score: Optional[float],
                                  rationale: str = "",
                                  origin: str = "mid_session") -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO portfolio_rotations "
                "(occurred_at, niche, dropped_market_id, dropped_market_score, "
                "added_market_id, added_market_score, rationale, origin) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (_now_iso(), niche, dropped_market_id, dropped_market_score,
                 added_market_id, added_market_score, str(rationale)[:500],
                 origin))
            self._conn.commit()
            return int(cur.lastrowid)

    def get_portfolio_rotations(self, niche: Optional[str] = None,
                                limit: int = 100) -> list[dict]:
        sql = "SELECT * FROM portfolio_rotations"
        params: list = []
        if niche:
            sql += " WHERE niche=?"
            params.append(niche)
        sql += " ORDER BY occurred_at DESC, rotation_id DESC LIMIT ?"
        params.append(int(max(1, limit)))
        return [dict(r) for r in self._query(sql, tuple(params))]

    def recent_high_severity_suggestion_market_ids(
        self, hours: float = 1.0, min_severity: int = 4,
    ) -> set:
        """Markets cited as evidence by an OPEN, high-severity suggestion seen in
        the last ``hours`` — the auditor-triggered decision-refresh signal
        (Sprint 11 §D). Niche-agnostic; reads only the suggestions table."""
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                               time.gmtime(time.time() - hours * 3600.0))
        rows = self._query(
            "SELECT evidence_markets_json FROM improvement_suggestions "
            "WHERE status IN ('open','in_progress') AND severity>=? "
            "AND last_seen_at >= ?", (int(min_severity), cutoff))
        out: set = set()
        for r in rows:
            try:
                for m in json.loads(r["evidence_markets_json"] or "[]"):
                    if m:
                        out.add(str(m))
            except (json.JSONDecodeError, ValueError):
                continue
        return out

    # ============================================================ Sprint 12
    # Live-activity instrumentation + auditor sampling hygiene. The orchestrator
    # publishes its current phase here on every transition (a single-row table so
    # the write is a cheap UPDATE); a custom log handler writes WARNING+ records
    # to recent_errors as a capped ring buffer. Both feed the /activity page via
    # the read-only activity_reader. The store stays ignorant of what a phase
    # *means* — it persists a label, a detail blob, and timestamps.
    def update_orchestrator_phase(self, phase: str,
                                  detail: Optional[dict] = None) -> None:
        """Publish the orchestrator's current phase. ``phase_started_at`` is
        bumped only when the phase label actually changes, so the dashboard can
        show 'in this phase since …'; ``last_updated_at`` and the detail blob
        refresh every call (cheap heartbeat on a single row)."""
        now = _now_iso()
        payload = json.dumps(detail or {}, default=str)
        with self._lock:
            row = self._conn.execute(
                "SELECT phase FROM orchestrator_state WHERE state_id=1"
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO orchestrator_state (state_id, phase, "
                    "phase_started_at, phase_detail_json, last_updated_at) "
                    "VALUES (1,?,?,?,?)", (phase, now, payload, now))
            elif row["phase"] == phase:
                self._conn.execute(
                    "UPDATE orchestrator_state SET phase_detail_json=?, "
                    "last_updated_at=? WHERE state_id=1", (payload, now))
            else:
                self._conn.execute(
                    "UPDATE orchestrator_state SET phase=?, phase_started_at=?, "
                    "phase_detail_json=?, last_updated_at=? WHERE state_id=1",
                    (phase, now, payload, now))
            self._conn.commit()

    def get_orchestrator_state(self) -> Optional[dict]:
        rows = self._query(
            "SELECT * FROM orchestrator_state WHERE state_id=1 LIMIT 1")
        if not rows:
            return None
        d = dict(rows[0])
        try:
            d["phase_detail"] = json.loads(d.get("phase_detail_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            d["phase_detail"] = {}
        return d

    def record_recent_error(self, severity: str, module: str, message: str,
                            context: Optional[dict] = None,
                            max_rows: int = 1000) -> None:
        """Append a WARNING+ record and rotate the ring buffer to ``max_rows``.
        Called by the store/error_logging handler; best-effort by construction
        (the handler swallows failures so logging can never crash a thread)."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO recent_errors (occurred_at, severity, module, "
                "message, context_json) VALUES (?,?,?,?,?)",
                (_now_iso(), str(severity)[:20], str(module or "")[:120],
                 str(message or "")[:1000],
                 json.dumps(context or {}, default=str)))
            self._conn.execute(
                "DELETE FROM recent_errors WHERE error_id NOT IN "
                "(SELECT error_id FROM recent_errors "
                " ORDER BY error_id DESC LIMIT ?)", (int(max(1, max_rows)),))
            self._conn.commit()

    def get_recent_errors(self, limit: int = 200) -> list[dict]:
        """Recent WARNING+ records, newest first (the orchestrator/test view;
        the dashboard reads the table directly through activity_reader)."""
        rows = self._query(
            "SELECT * FROM recent_errors ORDER BY error_id DESC LIMIT ?",
            (int(max(1, limit)),))
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["context"] = json.loads(d.get("context_json") or "{}")
            except (json.JSONDecodeError, ValueError):
                d["context"] = {}
            out.append(d)
        return out

    def get_most_recent_capability(self, niche: str) -> Optional[dict]:
        """The most recently registered capability for a niche (Sprint 12 §D):
        ``{name, niche, registered_at}`` or None. The auditor uses
        ``registered_at`` as a lower bound on the predictions it samples so it
        stops re-finding bugs a recent capability update already fixed."""
        rows = self._query(
            "SELECT name, niche, added_at FROM capabilities WHERE niche=? "
            "ORDER BY added_at DESC LIMIT 1", (niche,))
        if not rows:
            return None
        return {"name": rows[0]["name"], "niche": rows[0]["niche"],
                "registered_at": rows[0]["added_at"]}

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
