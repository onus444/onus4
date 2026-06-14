"""Structured-output tool definitions for the AuditorAI.

The auditor returns its findings ONLY through these forced tool calls — never as
free prose — so parsing can't break on a stray preamble (the same Sprint 4 fix
the prediction orchestrator uses). Two tools: record a new/resurfaced
suggestion, or mark an existing one obsolete because the symptom is gone.
"""

from __future__ import annotations

from audit.suggestion import SUGGESTION_CATEGORIES

RECORD_SUGGESTION_TOOL = {
    "name": "record_suggestion",
    "description": ("Record a single, concrete improvement suggestion you "
                    "identified during the audit. Call once per distinct issue. "
                    "Be specific and actionable — vague suggestions are noise."),
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {"type": "string",
                         "enum": list(SUGGESTION_CATEGORIES)},
            "severity": {"type": "integer", "minimum": 1, "maximum": 5,
                         "description": (
                             "1 cosmetic, 2 quality-of-life, 3 meaningful "
                             "inaccuracy, 4 systematic bug producing wrong "
                             "predictions, 5 integrity issue (predictions "
                             "misleading).")},
            "title": {"type": "string", "maxLength": 120,
                      "description": "One-line action, e.g. "
                                     "'fix PlayerResolver elite-handle preference'."},
            "description": {"type": "string", "maxLength": 2000,
                            "description": "Why this matters, what you saw, what "
                                           "would change."},
            "evidence_markets": {"type": "array", "items": {"type": "string"},
                                 "description": "2-5 market IDs that demonstrate "
                                                "the issue."},
            "evidence_summary": {"type": "string", "maxLength": 1000,
                                 "description": "Natural-language synthesis of "
                                                "the evidence."},
            "suggested_action": {"type": "string", "maxLength": 1500,
                                 "description": "Exact module(s) to look at plus "
                                                "a sketch of the fix."},
            "cursor_prompt_draft": {"type": "string", "maxLength": 4000,
                                    "description": "If appropriate, a "
                                                   "ready-to-paste Cursor prompt "
                                                   "to implement the fix."},
            "affected_niche": {"type": "string",
                               "description": "'chess' | 'cs2' | omit for "
                                              "cross-cutting."},
            "affected_module": {"type": "string",
                                "description": "e.g. "
                                               "'niches/chess/player_resolver.py'."},
        },
        "required": [
            "category", "severity", "title", "description",
            "evidence_markets", "suggested_action",
        ],
    },
}

MARK_SUGGESTION_OBSOLETE_TOOL = {
    "name": "mark_suggestion_obsolete",
    "description": ("Mark a previously-open suggestion as no longer relevant — "
                    "you can see in recent predictions that the symptom is "
                    "gone. Use the suggestion_id from the open-suggestions list "
                    "in your context."),
    "input_schema": {
        "type": "object",
        "properties": {
            "suggestion_id": {"type": "string"},
            "reason": {"type": "string", "maxLength": 500,
                       "description": "What you observed that shows it's fixed."},
        },
        "required": ["suggestion_id", "reason"],
    },
}

AUDITOR_WEB_SEARCH_TOOL = {
    "name": "web_search",
    "description": ("Verify a hypothesis you formed about a systematic bug, or "
                    "confirm a proposed data source exists. Bounded to a few "
                    "calls per audit cycle and rate-limited by the system — use "
                    "it only to turn a pattern into a verified finding."),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "The search query."},
        },
        "required": ["query"],
    },
}

AUDITOR_TOOLS = [RECORD_SUGGESTION_TOOL, MARK_SUGGESTION_OBSOLETE_TOOL]
