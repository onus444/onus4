"""The Suggestion — the atomic unit of self-improvement.

Every audit pass produces zero or more of these. A suggestion is any change to
the system that would make it better at its job: predicting the outcome of niche
prediction markets before they resolve, as accurately as possible, using as much
data as it can intelligently gather.

``suggestion_id`` is a STABLE hash of (category, affected_module,
title_normalized). That is what lets repeated hourly audits dedupe: re-finding
the same issue bumps ``times_resurfaced`` and ``last_seen_at`` instead of
spawning a duplicate row. A high resurface count is the strongest priority
signal the system has.

This module is deliberately dependency-free (stdlib only) so the dataclass and
the id/row helpers can be reused by the store row layer and the dashboard reader
without importing the auditor or any LLM client.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Literal

SuggestionCategory = Literal[
    "code",            # Logic change in the production code
    "prompt",          # Edit to a researcher / orchestrator prompt
    "data_source",     # Add or improve a data feed
    "config",          # Tune a numeric parameter or feature flag
    "architecture",    # Larger structural change
    "test",            # Add a regression test for a confirmed issue
]

SUGGESTION_CATEGORIES = (
    "code", "prompt", "data_source", "config", "architecture", "test",
)

SuggestionSeverity = Literal[1, 2, 3, 4, 5]
# 1: cosmetic / minor
# 2: quality-of-life
# 3: meaningful inaccuracy or missed edge
# 4: systematic bug producing wrong predictions
# 5: integrity issue — predictions are misleading or trust-undermining

SuggestionStatus = Literal[
    "open",        # Newly surfaced, awaiting triage
    "in_progress", # User has started acting on it
    "applied",     # Marked done by the user
    "dismissed",   # Not actionable / not worth doing
    "obsolete",    # Auditor noticed it's no longer relevant
]

SUGGESTION_STATUSES = (
    "open", "in_progress", "applied", "dismissed", "obsolete",
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_title(title: str) -> str:
    """Collapse whitespace + lowercase so trivially-different phrasings of the
    same finding hash to the same id (the dedupe key)."""
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def make_suggestion_id(category: str, affected_module: str | None,
                       title: str) -> str:
    """The stable dedupe hash. Two audits that find the same issue in the same
    module with the same (normalized) title produce the same id."""
    raw = f"{category}|{(affected_module or '').strip().lower()}|" \
          f"{_normalize_title(title)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def clamp_severity(value) -> int:
    """Severity is always an int in [1, 5]; junk degrades to 3 (meaningful)."""
    try:
        return max(1, min(5, int(value)))
    except (TypeError, ValueError):
        return 3


def normalize_category(value) -> str:
    v = str(value or "").strip().lower()
    return v if v in SUGGESTION_CATEGORIES else "code"


@dataclass
class Suggestion:
    suggestion_id: str           # stable hash so repeat-audits dedupe
    category: str                # one of SUGGESTION_CATEGORIES
    severity: int                # 1-5
    title: str                   # one-line summary
    description: str             # detailed explanation, ~1-3 paragraphs
    evidence_markets: list[str] = field(default_factory=list)
    evidence_summary: str = ""
    suggested_action: str = ""
    cursor_prompt_draft: str = ""
    affected_niche: str | None = None
    affected_module: str | None = None
    status: str = "open"
    first_seen_at: str = ""
    last_seen_at: str = ""
    times_resurfaced: int = 0
    notes_from_human: str = ""
    obsoleted_reason: str = ""
    obsoleted_at: str = ""

    # ----------------------------------------------------------- constructors
    @classmethod
    def create(cls, category: str, severity, title: str, description: str,
               evidence_markets=None, evidence_summary: str = "",
               suggested_action: str = "", cursor_prompt_draft: str = "",
               affected_niche: str | None = None,
               affected_module: str | None = None) -> "Suggestion":
        """Build a fresh suggestion, computing its stable id and clamping
        severity/category. Timestamps + resurface count are assigned by triage
        (which knows whether this id already exists)."""
        cat = normalize_category(category)
        sev = clamp_severity(severity)
        title = str(title or "").strip()[:120]
        return cls(
            suggestion_id=make_suggestion_id(cat, affected_module, title),
            category=cat,
            severity=sev,
            title=title,
            description=str(description or "")[:2000],
            evidence_markets=[str(m) for m in (evidence_markets or []) if m][:25],
            evidence_summary=str(evidence_summary or "")[:1000],
            suggested_action=str(suggested_action or "")[:1500],
            cursor_prompt_draft=str(cursor_prompt_draft or "")[:4000],
            affected_niche=(str(affected_niche) if affected_niche else None),
            affected_module=(str(affected_module) if affected_module else None),
        )

    @classmethod
    def from_tool_input(cls, payload: dict) -> "Suggestion":
        """Build from the auditor's ``record_suggestion`` tool call arguments."""
        payload = payload or {}
        return cls.create(
            category=payload.get("category"),
            severity=payload.get("severity"),
            title=payload.get("title", ""),
            description=payload.get("description", ""),
            evidence_markets=payload.get("evidence_markets") or [],
            evidence_summary=payload.get("evidence_summary", ""),
            suggested_action=payload.get("suggested_action", ""),
            cursor_prompt_draft=payload.get("cursor_prompt_draft", ""),
            affected_niche=payload.get("affected_niche"),
            affected_module=payload.get("affected_module"),
        )

    @classmethod
    def from_row(cls, row: dict) -> "Suggestion":
        """Rehydrate from a persisted ``improvement_suggestions`` row dict."""
        row = dict(row or {})
        try:
            evidence = json.loads(row.get("evidence_markets_json") or "[]")
        except (json.JSONDecodeError, ValueError):
            evidence = []
        return cls(
            suggestion_id=row.get("suggestion_id", ""),
            category=row.get("category", "code"),
            severity=clamp_severity(row.get("severity", 3)),
            title=row.get("title", ""),
            description=row.get("description", ""),
            evidence_markets=list(evidence),
            evidence_summary=row.get("evidence_summary") or "",
            suggested_action=row.get("suggested_action") or "",
            cursor_prompt_draft=row.get("cursor_prompt_draft") or "",
            affected_niche=row.get("affected_niche"),
            affected_module=row.get("affected_module"),
            status=row.get("status") or "open",
            first_seen_at=row.get("first_seen_at") or "",
            last_seen_at=row.get("last_seen_at") or "",
            times_resurfaced=int(row.get("times_resurfaced") or 0),
            notes_from_human=row.get("notes_from_human") or "",
            obsoleted_reason=row.get("obsoleted_reason") or "",
            obsoleted_at=row.get("obsoleted_at") or "",
        )

    # ------------------------------------------------------------------- rows
    def evidence_markets_json(self) -> str:
        return json.dumps(list(self.evidence_markets), default=str)

    def merge_evidence(self, other: "Suggestion") -> None:
        """Fold another same-id finding's evidence/severity into this one (used
        when one audit batch emits the same suggestion twice)."""
        seen = set(self.evidence_markets)
        for m in other.evidence_markets:
            if m not in seen:
                self.evidence_markets.append(m)
                seen.add(m)
        self.severity = max(self.severity, other.severity)
        if not self.cursor_prompt_draft and other.cursor_prompt_draft:
            self.cursor_prompt_draft = other.cursor_prompt_draft
