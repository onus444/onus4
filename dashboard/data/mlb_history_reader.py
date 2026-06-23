"""Read-only angle report card — past days' angles and whether each came true.

The niche records every delivered angle to ``mlb_thesis_ledger`` and stamps each
with its real box-score outcome on settlement. This reader turns that ledger into
an operator-facing report card: pick a date, see every angle the system made, the
expected metric it was built on, and a ✅ / ❌ / pending verdict — so you can look
back at yesterday's calls and see which were right.

Read-only and dashboard-side (it must not import the niche), so the tiny
``market_type -> expected stamp`` map is mirrored locally from
``niches.mlb.thesis._EXPECTED_METRIC``; both are presentation knowledge.
"""

from __future__ import annotations

import json
import sqlite3

from dashboard.data._conn import ro_connect
from engine.niche_labels import prop_line_label

# Mirror of niches.mlb.thesis._EXPECTED_METRIC (the dashboard can't import the
# niche). market_type -> (evidence key holding the model's expected count, label).
_EXPECTED = {
    "player_strikeouts": ("expected_strikeouts", "K"),
    "player_hits": ("expected_hits", "hits"),
    "player_home_run": ("expected_hr", "HR"),
    "player_total_bases": ("expected_total_bases", "total bases"),
    "player_hits_runs_rbis": ("expected_hrr", "H+R+RBI"),
}


def _q(path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    """Read-only query; an absent ledger (older/empty DB) yields []."""
    try:
        with ro_connect(path) as conn:
            return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def available_dates(path: str, limit: int = 14) -> list[str]:
    """Central-time dates that have recorded angles, newest first — the picker."""
    rows = _q(path, "SELECT DISTINCT date_ct FROM mlb_thesis_ledger "
              "WHERE date_ct IS NOT NULL ORDER BY date_ct DESC LIMIT ?",
              (int(max(1, limit)),))
    return [r["date_ct"] for r in rows]


def angle_report(path: str, date_ct: str) -> dict:
    """``{date, summary, angles}`` — every angle made on ``date_ct`` with its
    expected metric, the lean, and whether it came true."""
    if not date_ct:
        return {"date": None, "summary": _summary([]), "angles": []}
    rows = _q(path, "SELECT * FROM mlb_thesis_ledger WHERE date_ct = ? "
              "ORDER BY game_pk, conviction DESC", (date_ct,))
    angles = [_format_angle(r) for r in rows]
    return {"date": date_ct, "summary": _summary(angles), "angles": angles}


def data_gap_summary(path: str, limit: int = 500) -> list[dict]:
    """Across recent angles, how often each enrichment layer was MISSING — the
    prioritized data wishlist. The layer at the top, if wired, would sharpen the
    most angles. Read from each angle's ``thin_enrichment`` validation flag."""
    rows = _q(path, "SELECT evidence_json FROM mlb_thesis_ledger "
              "ORDER BY id DESC LIMIT ?", (int(max(1, limit)),))
    counts: dict[str, int] = {}
    total = 0
    for r in rows:
        total += 1
        for layer in _missing_layers(_parse(r["evidence_json"])):
            counts[layer] = counts.get(layer, 0) + 1
    out = [{"layer": k, "count": v,
            "pct": (v / total) if total else 0.0}
           for k, v in counts.items()]
    out.sort(key=lambda d: d["count"], reverse=True)
    return out


def _missing_layers(evidence: dict) -> list[str]:
    """Mirror of niches.mlb.thesis.missing_layers (no niche import from here)."""
    for flag in (evidence or {}).get("validation_flags") or []:
        if str(flag).startswith("thin_enrichment:"):
            return [x for x in str(flag).split(":", 1)[1].split(",") if x]
    return []


def _format_angle(row: sqlite3.Row) -> dict:
    d = dict(row)
    evidence = _parse(d.get("evidence_json"))
    exp_v, exp_s = _expected(d.get("market_type"), evidence)
    outcome = d.get("outcome")
    side = str(d.get("side") or "").upper()
    return {
        "player": d.get("player"),
        "market_type": d.get("market_type"),
        "label": _label(d, exp_s),
        "side": side,
        "line": d.get("line"),
        "threshold_mode": d.get("threshold_mode"),
        "model_prob": d.get("model_prob"),
        "confidence": d.get("confidence"),
        "conviction": d.get("conviction"),
        "expected_value": exp_v,
        "expected_stat": exp_s,
        "expected_display": (f"{exp_v:.1f} {exp_s}"
                             if exp_v is not None and exp_s else None),
        "actual_value": d.get("actual_value"),
        "opposing_pitcher": d.get("opposing_pitcher"),
        # The verdict the operator scans for.
        "result": ("pending" if outcome is None
                   else ("correct" if outcome else "wrong")),
    }


def _label(d: dict, stat: str | None) -> str:
    """A readable angle label: 'BACK — Aaron Judge 2+ total bases'. The line text
    comes from the niche's single source of truth (via engine), so the report card
    shows exactly the line the model evaluated — no re-derived rounding."""
    verb = "BACK" if str(d.get("side") or "").upper() == "YES" else "FADE"
    line_str = prop_line_label(d.get("line"), d.get("threshold_mode"), stat or "") \
        if d.get("line") is not None else ""
    return f"{verb} — {d.get('player')} {line_str}".strip()


def _summary(angles: list[dict]) -> dict:
    settled = [a for a in angles if a["result"] != "pending"]
    correct = sum(1 for a in settled if a["result"] == "correct")
    return {
        "total": len(angles),
        "settled": len(settled),
        "pending": len(angles) - len(settled),
        "correct": correct,
        "wrong": len(settled) - correct,
        "accuracy": (correct / len(settled)) if settled else None,
    }


def _expected(market_type, evidence: dict):
    key, stat = _EXPECTED.get(market_type or "", (None, None))
    if not key:
        return None, None
    v = (evidence or {}).get(key)
    try:
        return (float(v), stat) if v is not None else (None, None)
    except (TypeError, ValueError):
        return None, None


def _parse(raw) -> dict:
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
