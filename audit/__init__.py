"""The onus4 self-improvement layer (Sprint 9).

A read-only subsystem that observes recent predictions and their outcomes,
identifies concrete ways the system could predict better, and surfaces those as
structured ``Suggestion`` rows for human triage on the dashboard's
``/improvements`` page. It NEVER modifies a prediction, ledger, or niche — its
only writes are to the ``improvement_suggestions`` and ``audit_history`` tables.

SRP boundary: this package imports only ``store/`` (the databases) and
``engine/llm_budget`` (the shared budget abstraction). It imports no
niche-specific code, no ``engine/`` prediction logic, and no ``discovery/`` —
so it could be lifted into its own repository with just those two dependencies,
and a new niche is audited with zero changes here (auditing is niche-agnostic).
"""

from audit.auditor import AuditCycleResult, AuditorAI
from audit.suggestion import (
    SUGGESTION_CATEGORIES,
    Suggestion,
    make_suggestion_id,
)
from audit.web_search import WebSearch

__all__ = [
    "AuditorAI",
    "AuditCycleResult",
    "Suggestion",
    "SUGGESTION_CATEGORIES",
    "make_suggestion_id",
    "WebSearch",
]
