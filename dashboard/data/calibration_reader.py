"""Calibration views over ``model_predictions_settled`` (memory DB).

This module renders calibration; it does not invent calibration math. The Brier
and log-loss primitives are imported from ``store.calibration`` so the dashboard
and the bot compute identical numbers. Everything here is read-only.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from typing import Optional

from dashboard.data._conn import ro_connect
from store.calibration import brier, log_loss

log = logging.getLogger(__name__)


def _q(path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    try:
        with ro_connect(path) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        log.warning("calibration_reader query failed: %s", exc)
        return []


def _samples(path: str, niche: str, model_name: str, market_type: str,
             window_days: Optional[int] = None) -> list[sqlite3.Row]:
    sql = ("SELECT predicted_prob, ai_adjusted_prob, outcome_yes, "
           "substr(settled_at, 1, 10) AS day, settled_at "
           "FROM model_predictions_settled "
           "WHERE niche = ? AND model_name = ? AND market_type = ? "
           "AND predicted_prob IS NOT NULL AND outcome_yes IS NOT NULL")
    params: list = [niche, model_name, market_type]
    if window_days is not None:
        sql += f" AND settled_at >= datetime('now', '-{int(window_days)} days')"
    sql += " ORDER BY settled_at ASC"
    return _q(path, sql, tuple(params))


def get_rolling_brier(path: str, niche: str, model_name: str, market_type: str,
                      window_days: int = 90) -> list[tuple]:
    """Daily cumulative Brier across the window — the learning curve. Each
    point is (date, brier_so_far, n_so_far); a descending line = improving."""
    rows = _samples(path, niche, model_name, market_type, window_days)
    pairs: list[tuple[float, int]] = []
    by_day: dict[str, tuple[float, int]] = {}
    for r in rows:
        pairs.append((float(r["predicted_prob"]),
                      1 if r["outcome_yes"] else 0))
        b = brier(pairs)
        by_day[r["day"]] = (round(b, 4) if b is not None else None, len(pairs))
    return [(day, b, n) for day, (b, n) in by_day.items()]


def get_calibration_plot_data(path: str, niche: str, model_name: str,
                              market_type: str) -> list[tuple]:
    """(predicted_prob, outcome_yes) pairs for a calibration scatter."""
    rows = _samples(path, niche, model_name, market_type)
    return [(float(r["predicted_prob"]), bool(r["outcome_yes"])) for r in rows]


def get_model_summary(path: str, niche: str, model_name: str,
                      market_type: str) -> dict:
    """Headline numbers for one niche × model × market_type combination."""
    rows = _samples(path, niche, model_name, market_type)
    quant_pairs = [(float(r["predicted_prob"]), 1 if r["outcome_yes"] else 0)
                   for r in rows]
    helped = hurt = 0
    for r in rows:
        ai = r["ai_adjusted_prob"]
        if ai is None:
            continue
        o = 1.0 if r["outcome_yes"] else 0.0
        q = float(r["predicted_prob"])
        if abs(ai - q) <= 1e-9:
            continue
        if abs(ai - o) < abs(q - o):
            helped += 1
        else:
            hurt += 1
    b = brier(quant_pairs)
    ll = log_loss(quant_pairs)
    return {
        "niche": niche, "model_name": model_name, "market_type": market_type,
        "samples": len(quant_pairs),
        "brier": round(b, 4) if b is not None else None,
        "log_loss": round(ll, 4) if ll is not None else None,
        "ai_helped": helped, "ai_hurt": hurt,
    }


def get_model_combos(path: str, min_samples: int = 5) -> list[dict]:
    """Every niche × model × market_type with ≥ ``min_samples`` settled rows —
    the calibration page iterates these to draw charts."""
    rows = _q(path,
              "SELECT niche, model_name, market_type, COUNT(*) AS n "
              "FROM model_predictions_settled WHERE predicted_prob IS NOT NULL "
              "AND outcome_yes IS NOT NULL GROUP BY niche, model_name, "
              "market_type HAVING n >= ? ORDER BY n DESC",
              (int(max(1, min_samples)),))
    return [dict(r) for r in rows]


def get_niche_brier(path: str, niche: str, window_days: int = 90) -> dict:
    """Rolling Brier across ALL of a niche's models (the home-card number),
    with a coarse improving/worsening trend from first vs second half."""
    rows = _q(path,
              "SELECT predicted_prob, ai_adjusted_prob, outcome_yes, settled_at "
              "FROM model_predictions_settled WHERE niche = ? "
              "AND predicted_prob IS NOT NULL AND outcome_yes IS NOT NULL "
              f"AND settled_at >= datetime('now', '-{int(window_days)} days') "
              "ORDER BY settled_at ASC", (niche,))
    pairs = [(float(r["predicted_prob"]), 1 if r["outcome_yes"] else 0)
             for r in rows]
    helped = hurt = 0
    for r in rows:
        ai = r["ai_adjusted_prob"]
        if ai is None:
            continue
        o = 1.0 if r["outcome_yes"] else 0.0
        q = float(r["predicted_prob"])
        if abs(ai - q) <= 1e-9:
            continue
        helped += 1 if abs(ai - o) < abs(q - o) else 0
        hurt += 1 if abs(ai - o) >= abs(q - o) else 0
    trend = "flat"
    if len(pairs) >= 6:
        mid = len(pairs) // 2
        first, second = brier(pairs[:mid]), brier(pairs[mid:])
        if first is not None and second is not None:
            if second < first - 1e-6:
                trend = "improving"
            elif second > first + 1e-6:
                trend = "worsening"
    b = brier(pairs)
    return {"niche": niche, "n": len(pairs),
            "brier": round(b, 4) if b is not None else None,
            "trend": trend, "ai_helped": helped, "ai_hurt": hurt}


def get_niche_brier_sparkline(path: str, niche: str, days: int = 7) -> list[float]:
    """A short daily cumulative-Brier series for the home-card sparkline."""
    rows = _q(path,
              "SELECT predicted_prob, outcome_yes, substr(settled_at,1,10) AS day "
              "FROM model_predictions_settled WHERE niche = ? "
              "AND predicted_prob IS NOT NULL AND outcome_yes IS NOT NULL "
              f"AND settled_at >= datetime('now', '-{int(days)} days') "
              "ORDER BY settled_at ASC", (niche,))
    pairs: list[tuple[float, int]] = []
    by_day: dict[str, float] = {}
    for r in rows:
        pairs.append((float(r["predicted_prob"]), 1 if r["outcome_yes"] else 0))
        b = brier(pairs)
        if b is not None:
            by_day[r["day"]] = round(b, 4)
    return list(by_day.values())


def get_subject_calibration_leaderboard(path: str, niche: str,
                                        best: bool = True,
                                        limit: int = 10) -> list[dict]:
    """Per-subject Brier leaderboard. Subjects live as a JSON list in
    ``subjects_json``; we expand them in Python (portable across SQLite builds
    with or without the JSON1 extension) and rank by calibration."""
    rows = _q(path,
              "SELECT subjects_json, predicted_prob, outcome_yes "
              "FROM model_predictions_settled WHERE niche = ? "
              "AND predicted_prob IS NOT NULL AND outcome_yes IS NOT NULL",
              (niche,))
    by_subject: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for r in rows:
        try:
            subjects = json.loads(r["subjects_json"] or "[]")
        except (json.JSONDecodeError, ValueError):
            subjects = []
        pair = (float(r["predicted_prob"]), 1 if r["outcome_yes"] else 0)
        for s in subjects:
            if s:
                by_subject[str(s)].append(pair)
    board = []
    for subject, pairs in by_subject.items():
        if len(pairs) < 3:               # too few samples to rank a subject
            continue
        b = brier(pairs)
        board.append({"subject": subject, "brier": round(b, 4), "n": len(pairs)})
    board.sort(key=lambda d: d["brier"], reverse=not best)
    return board[:int(max(1, limit))]
