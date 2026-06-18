"""Improvement suggestions: the self-improvement layer's persistence surface.
The auditor writes duck-typed Suggestion objects here; the dashboard reads plain
row dicts. This repo stays ignorant of what a Suggestion *means* (so ``store/``
never imports ``audit/``). One bounded context — the suggestion queue."""

from __future__ import annotations

import json
import time
from typing import Optional

from store.db import now_iso


class SuggestionsRepo:
    def __init__(self, db) -> None:
        self._db = db

    def upsert_suggestion(self, s) -> None:
        """Insert or replace one improvement suggestion. ``s`` is duck-typed:
        any object exposing the Suggestion fields. The caller (triage) has
        already computed the seen/resurfaced bookkeeping — this is a straight
        write."""
        evidence = getattr(s, "evidence_markets_json", None)
        evidence_json = (evidence() if callable(evidence)
                         else json.dumps(list(getattr(s, "evidence_markets", [])),
                                         default=str))
        self._db.execute(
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
             getattr(s, "first_seen_at", "") or now_iso(),
             getattr(s, "last_seen_at", "") or now_iso(),
             int(getattr(s, "times_resurfaced", 0) or 0),
             getattr(s, "notes_from_human", "") or "",
             getattr(s, "obsoleted_reason", "") or "",
             getattr(s, "obsoleted_at", "") or ""))

    def get_suggestion(self, suggestion_id: str) -> Optional[dict]:
        rows = self._db.query(
            "SELECT * FROM improvement_suggestions WHERE suggestion_id=? LIMIT 1",
            (suggestion_id,))
        return dict(rows[0]) if rows else None

    def get_open_suggestions(self, niche: Optional[str] = None,
                             min_severity: int = 1) -> list[dict]:
        """Open suggestions, highest priority first. ``open`` means any
        not-yet-closed status (open / in_progress) — the actionable queue."""
        sql = ("SELECT * FROM improvement_suggestions WHERE "
               "status IN ('open','in_progress') AND severity>=?")
        params: list = [int(min_severity)]
        if niche:
            sql += " AND affected_niche=?"
            params.append(niche)
        sql += (" ORDER BY severity DESC, times_resurfaced DESC, "
                "last_seen_at DESC")
        return [dict(r) for r in self._db.query(sql, tuple(params))]

    def mark_suggestion_status(self, suggestion_id: str, status: str,
                               note: str = "", fixed_in_commit: str = "",
                               obsoleted_by: str = "operator") -> None:
        """Apply a status transition (open / in_progress / applied / dismissed /
        obsolete). For ``obsolete`` the reason + timestamp + who-obsoleted-it are
        recorded; otherwise a non-empty ``note`` is stored. ``fixed_in_commit``
        is stored on any transition where supplied."""
        now = now_iso()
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
        self._db.execute(
            "UPDATE improvement_suggestions SET " + ", ".join(sets)
            + " WHERE suggestion_id=?", tuple(params))

    def recent_high_severity_suggestion_market_ids(
        self, hours: float = 1.0, min_severity: int = 4,
    ) -> set:
        """Markets cited as evidence by an OPEN, high-severity suggestion seen in
        the last ``hours`` — the auditor-triggered decision-refresh signal."""
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                               time.gmtime(time.time() - hours * 3600.0))
        rows = self._db.query(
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
