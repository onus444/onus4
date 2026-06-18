"""Triage: turn raw findings into persistable, deduplicated Suggestions.

The auditor's ``record_suggestion`` tool calls and the deterministic heuristic
findings both flow through here. Triage:

  * normalizes each into a ``Suggestion`` (clamping severity to 1-5, defaulting
    a bad category to 'code'),
  * deduplicates within the batch by ``suggestion_id`` (merging evidence, keeping
    the higher severity),
  * stamps timestamps and the resurface counter against what memory already
    holds (re-finding an issue bumps ``times_resurfaced`` and preserves the
    human's triage status/notes — it never resets a dismissed/applied row to
    'open').

Reads ``store/`` (via ``memory.get_suggestion``) only.
"""

from __future__ import annotations

import logging
import time

from audit.suggestion import Suggestion

log = logging.getLogger(__name__)

# A suggestion the operator (or the auditor) has already closed. Re-finding the
# same issue must NOT drag it back into the live queue or bump its resurface
# counter — that was the "fixed issues keep getting re-flagged" failure mode.
_TERMINAL_STATUSES = ("applied", "dismissed", "obsolete")


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _coerce(item) -> Suggestion:
    """Accept either a tool-call dict or an already-built Suggestion."""
    if isinstance(item, Suggestion):
        # Re-create so severity/category/id are re-normalized consistently.
        return Suggestion.create(
            category=item.category, severity=item.severity, title=item.title,
            description=item.description, evidence_markets=item.evidence_markets,
            evidence_summary=item.evidence_summary,
            suggested_action=item.suggested_action,
            cursor_prompt_draft=item.cursor_prompt_draft,
            affected_niche=item.affected_niche,
            affected_module=item.affected_module)
    return Suggestion.from_tool_input(dict(item or {}))


def triage_suggestions(raw_items, memory=None) -> list[Suggestion]:
    """Normalize, dedupe, and stamp a batch of raw findings.

    Returns the list ready to ``memory.upsert_suggestion``. A returned
    suggestion's ``times_resurfaced == 0`` iff it is brand new this is the first
    time the system has seen it (the auditor uses that to count new vs
    resurfaced)."""
    now = _now_iso()
    by_id: dict[str, Suggestion] = {}
    for item in (raw_items or []):
        s = _coerce(item)
        if not s.title:
            continue
        existing = by_id.get(s.suggestion_id)
        if existing is not None:
            existing.merge_evidence(s)
        else:
            by_id[s.suggestion_id] = s

    out: list[Suggestion] = []
    for s in by_id.values():
        prior = None
        if memory is not None:
            try:
                prior = memory.get_suggestion(s.suggestion_id)
            except Exception:  # noqa: BLE001 — a missing row ≠ a crash
                prior = None
        if prior:
            prior_status = prior.get("status") or "open"
            # A closed suggestion stays closed: re-finding it must not resurface
            # it or bump its counter. Drop it from this cycle's output entirely
            # so it never re-enters the live queue (the operator can reopen it
            # manually if the issue genuinely returns).
            if prior_status in _TERMINAL_STATUSES:
                log.debug("triage: skipping resurface of %s (status=%s)",
                          s.suggestion_id, prior_status)
                continue
            s.first_seen_at = prior.get("first_seen_at") or now
            s.last_seen_at = now
            s.times_resurfaced = int(prior.get("times_resurfaced") or 0) + 1
            # Preserve human triage: never stomp an in_progress status back to
            # 'open', and keep the operator's note.
            if prior_status != "open":
                s.status = prior_status
            s.notes_from_human = prior.get("notes_from_human") or ""
        else:
            s.first_seen_at = now
            s.last_seen_at = now
            s.times_resurfaced = 0
        out.append(s)
    return out
