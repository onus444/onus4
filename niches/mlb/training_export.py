"""Flatten the settled angle ledger into a training-ready dataset.

Single responsibility: turn settled-angle rows (each carrying the complete
``features_json`` vector + its label) into flat, rectangular records — and a CSV —
ready to hand to whatever retrains the models. Pure transformation: it reads no
database (the repo's job) and writes no file (the export script's job), so it is
fully unit-testable and never raises on one odd row.

Each record is ``[label + identity columns] + [feature columns]``: the outcome and
actual value first (the targets), then the angle's identity, then every signal
the system used. Nested values (lists/dicts like validation_flags) are JSON-
encoded so the table stays rectangular.
"""

from __future__ import annotations

import csv
import io
import json

# Columns that lead every record: the learning TARGETS, then the angle's identity.
_LEAD_COLUMNS = (
    "outcome", "actual_value", "market_type", "side", "line", "threshold_mode",
    "model_prob", "confidence", "date_ct", "player", "game_pk",
)


def training_records(rows: list[dict]) -> list[dict]:
    """One flat record per settled angle: its label + identity columns followed by
    its full feature vector (from ``features_json``). Feature keys never clobber a
    lead column (a collision is prefixed ``feat_``); nested values are JSON-encoded
    so every value is a scalar string/number."""
    out: list[dict] = []
    for row in rows:
        rec = {col: row.get(col) for col in _LEAD_COLUMNS}
        for key, val in _parse(row.get("features_json")).items():
            col = key if key not in rec else f"feat_{key}"
            rec[col] = val if _is_scalar(val) else json.dumps(val, default=str)
        out.append(rec)
    return out


def to_csv(records: list[dict]) -> str:
    """A rectangular CSV of the records: lead columns first (in their fixed order),
    then every feature column, sorted, so the header is stable across exports.
    Empty string when there's nothing to export."""
    if not records:
        return ""
    present_lead = [c for c in _LEAD_COLUMNS
                    if any(c in r for r in records)]
    feature_cols = sorted({k for r in records for k in r}
                          - set(_LEAD_COLUMNS))
    fieldnames = present_lead + feature_cols
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for rec in records:
        writer.writerow(rec)
    return buf.getvalue()


def _parse(raw) -> dict:
    try:
        val = json.loads(raw or "{}")
        return val if isinstance(val, dict) else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _is_scalar(value) -> bool:
    return isinstance(value, (str, int, float, bool)) or value is None
