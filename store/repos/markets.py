"""The market book: discovered markets, the predictions made against them, the
priority/follow lifecycle, and settlement. One bounded context — everything that
answers "what markets do we know and what did we say about them."
"""

from __future__ import annotations

import json
import sqlite3
import time

from discovery.market_discovery import DiscoveredMarket
from store.db import now_iso


class MarketsRepo:
    def __init__(self, db) -> None:
        self._db = db

    # ----------------------------------------------------- discovered markets
    def upsert_market(self, market: DiscoveredMarket) -> None:
        """Insert or update a discovered market. First insert pins
        ``first_seen_at`` and ``volume_at_discovery``; subsequent calls refresh
        ``last_seen_at`` and the running ``volume_at_close`` (the latest volume
        we've observed — frozen at the value seen last before settlement)."""
        now = now_iso()
        meta = json.dumps(market.metadata, default=str)
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT first_seen_at FROM discovered_markets WHERE market_id=?",
                (market.market_id,)).fetchone()
            if existing is None:
                conn.execute(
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
                conn.execute(
                    "UPDATE discovered_markets SET niche=?, series_ticker=?, "
                    "event_ticker=?, title=?, category=?, metadata_json=?, "
                    "last_seen_at=?, closes_at=?, volume_at_close=? "
                    "WHERE market_id=?",
                    (market.niche, market.series_ticker, market.event_ticker,
                     market.title, market.category, meta, now,
                     market.closes_at, market.volume, market.market_id),
                )

    def get_known_markets(self, niche: str, settled: bool = False) -> list[dict]:
        """All known markets for a niche. ``settled=False`` returns only open
        ones (the common case — what to scan); ``settled=True`` returns only
        resolved ones (for learning extraction)."""
        rows = self._db.query(
            "SELECT * FROM discovered_markets WHERE niche=? AND settled=? "
            "ORDER BY volume_at_close DESC",
            (niche, 1 if settled else 0))
        return [self._market_row(r) for r in rows]

    def is_known(self, market_id: str) -> bool:
        return bool(self._db.query(
            "SELECT 1 FROM discovered_markets WHERE market_id=? LIMIT 1",
            (market_id,)))

    def get_market(self, market_id: str) -> dict | None:
        """One discovered-market row by id (with parsed metadata), or None."""
        rows = self._db.query(
            "SELECT * FROM discovered_markets WHERE market_id=? LIMIT 1",
            (market_id,))
        return self._market_row(rows[0]) if rows else None

    def merge_market_metadata(self, market_id: str, patch: dict) -> None:
        """Shallow-merge ``patch`` into a known market's stored metadata JSON.

        Used to persist game-resolution facts (matched_game_pk, home/away team
        ids, game_datetime, subject_player_team_id) back onto a followed market
        after a successful predict, so the reprice loop, live board, and auditor
        read the SAME association the model priced on instead of re-resolving (or
        flagging it 'off-slate') every cycle. No-op for an unknown market or an
        empty patch. Keys with a None value are skipped so a transient miss never
        erases a previously-resolved fact."""
        if not market_id or not patch:
            return
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT metadata_json FROM discovered_markets WHERE market_id=?",
                (market_id,)).fetchone()
            if row is None:
                return
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except (json.JSONDecodeError, ValueError, TypeError):
                meta = {}
            changed = False
            for k, v in patch.items():
                if v is None:
                    continue
                if meta.get(k) != v:
                    meta[k] = v
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE discovered_markets SET metadata_json=? "
                    "WHERE market_id=?",
                    (json.dumps(meta, default=str), market_id))

    def get_market_history_for_subject(self, niche: str,
                                       subject: str) -> list[dict]:
        """All past SETTLED markets whose metadata mentions ``subject`` (a
        case-insensitive substring of the stored metadata JSON), with outcomes."""
        if not subject:
            return []
        rows = self._db.query(
            "SELECT * FROM discovered_markets WHERE niche=? AND settled=1 AND "
            "LOWER(metadata_json) LIKE ?",
            (niche, f"%{subject.lower()}%"))
        return [self._market_row(r) for r in rows]

    # ----------------------------------------------- prioritization / follow
    def record_priority(self, market_id: str, niche: str, score: float,
                        rank: int, reason: str, predicted: bool) -> None:
        """Persist a market's priority for this cycle. ``predicted`` markets are
        marked followed; tracked-but-not-predicted ones are not."""
        self._db.execute(
            "UPDATE discovered_markets SET priority_score=?, priority_rank=?, "
            "priority_reason=?, priority_at=? WHERE market_id=?",
            (round(float(score), 4), int(rank), str(reason)[:300], now_iso(),
             market_id))
        if predicted:
            self.mark_following(market_id, niche,
                                f"prioritized rank {rank} (score {score:.2f})")

    def get_tracked_markets(self, niche: str) -> list[dict]:
        """Markets scored this cycle but NOT followed, richest priority first."""
        rows = self._db.query(
            "SELECT * FROM discovered_markets WHERE niche=? AND settled=0 AND "
            "priority_score IS NOT NULL AND COALESCE(following,0)=0 "
            "ORDER BY priority_score DESC", (niche,))
        return [self._market_row(r) for r in rows]

    def mark_following(self, market_id: str, niche: str, reason: str) -> None:
        self._db.execute(
            "UPDATE discovered_markets SET following=1, follow_reason=?, "
            "follow_at=? WHERE market_id=?",
            (str(reason)[:300], now_iso(), market_id))

    def get_followed_markets(self, niche: str) -> list[dict]:
        """All currently-followed (and not-yet-settled) markets for a niche."""
        rows = self._db.query(
            "SELECT * FROM discovered_markets WHERE niche=? AND "
            "COALESCE(following,0)=1 AND settled=0 "
            "ORDER BY priority_score DESC", (niche,))
        return [self._market_row(r) for r in rows]

    def mark_unfollowed(self, market_id: str, reason: str) -> None:
        """Stop following a market (settled, closed, deprioritized)."""
        self._db.execute(
            "UPDATE discovered_markets SET following=0, follow_reason=? "
            "WHERE market_id=?", (str(reason)[:300], market_id))

    # ------------------------------------------------------------ predictions
    def record_prediction(self, market_id: str, niche: str,
                          prediction_data: dict) -> None:
        """Record a prediction against a known market. ``prediction_data`` keys
        (all optional): model_prob, ai_adjusted_prob, implied_prob, net_edge,
        decision ('BET'|'PASS'), pass_reason."""
        self._db.execute(
            "INSERT INTO market_predictions "
            "(market_id, niche, predicted_at, model_prob, ai_adjusted_prob, "
            "implied_prob, net_edge, decision, pass_reason, outcome_correct) "
            "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
            (market_id, niche, now_iso(),
             prediction_data.get("model_prob"),
             prediction_data.get("ai_adjusted_prob"),
             prediction_data.get("implied_prob"),
             prediction_data.get("net_edge"),
             prediction_data.get("decision"),
             prediction_data.get("pass_reason")),
        )

    def get_latest_prediction(self, market_id: str) -> dict | None:
        """The most recent prediction row for a market (model_prob,
        ai_adjusted_prob, implied_prob, net_edge, decision), or None. Powers the
        live board's edge-vs-market display without a ledger join."""
        rows = self._db.query(
            "SELECT model_prob, ai_adjusted_prob, implied_prob, net_edge, "
            "decision, pass_reason, predicted_at FROM market_predictions "
            "WHERE market_id=? ORDER BY id DESC LIMIT 1", (market_id,))
        return dict(rows[0]) if rows else None

    def settle_market(self, market_id: str, outcome_yes: bool) -> None:
        """Mark a market settled and backfill ``outcome_correct`` for every
        prediction recorded against it. A prediction is 'correct' when the side
        it leaned (final prob >= 0.5 → YES) matches the outcome."""
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE discovered_markets SET settled=1, outcome_yes=?, "
                "following=0 WHERE market_id=?",
                (1 if outcome_yes else 0, market_id))
            preds = conn.execute(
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
                conn.execute(
                    "UPDATE market_predictions SET outcome_correct=? WHERE id=?",
                    (correct, p["id"]))

    def get_unsettled_markets(self, niche: str) -> list[dict]:
        """Markets we've predicted on but haven't settled yet — the settlement
        poller's work list."""
        rows = self._db.query(
            "SELECT DISTINCT d.* FROM discovered_markets d "
            "JOIN market_predictions p ON p.market_id = d.market_id "
            "WHERE d.niche=? AND d.settled=0", (niche,))
        return [self._market_row(r) for r in rows]

    # ------------------------------------------------- audit-sampling reads
    def get_recent_predictions(self, niche: str, lookback_hours: float = 1.0,
                               limit: int = 200) -> list[dict]:
        """Latest prediction per market in a niche within the lookback window,
        joined to its market metadata + settled outcome. The audit sampler's
        memory-side feed (the ledger supplies the AI reasoning text)."""
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                               time.gmtime(time.time() - lookback_hours * 3600.0))
        rows = self._db.query(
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
        rows = self._db.query(
            "SELECT COUNT(*) AS n FROM market_predictions mp "
            "JOIN discovered_markets d ON d.market_id = mp.market_id "
            "WHERE mp.niche=? AND LOWER(d.metadata_json) LIKE ?",
            (niche, f"%{subject.lower()}%"))
        return int(rows[0]["n"]) if rows else 0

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
