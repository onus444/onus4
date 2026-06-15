"""Startup audits — the operator's "what did the bot do when it last woke up?"
trail (Sprint 11).

A list of every startup ritual the bot has run (timestamp, duration, a summary
of what changed) and a per-ritual detail view of the five-step record: capability
deltas, portfolio actions, decisions made, auditor priming. Reads only the store
(via memory_reader) — no engine, niche, or reporting imports.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from dashboard.data import memory_reader as mem
from dashboard.routes import _common as ctx

router = APIRouter()


def _summarize(audit: dict) -> dict:
    """Fold a raw audit row into the compact counts the list/detail want."""
    step3 = audit.get("step_3_portfolio") or {}
    step4 = audit.get("step_4_decisions") or {}
    step1 = audit.get("step_1_capabilities") or {}
    return {
        **audit,
        "decisions_made": len(step4.get("decisions_made", []) or []),
        "decisions_skipped": len(step4.get("decisions_skipped", []) or []),
        "unfollowed": len(step3.get("unfollowed", []) or []),
        "added": len(step3.get("added", []) or []),
        "kept": len(step3.get("kept", []) or []),
        "deltas_added": len(step1.get("deltas_added", []) or []),
        "deltas_removed": len(step1.get("deltas_removed", []) or []),
    }


@router.get("/startup-audits")
def startup_audits(request: Request):
    c = ctx.cfg(request)
    audits = [_summarize(a) for a in mem.get_startup_audits(c.memory_path,
                                                            limit=100)]
    return ctx.render(request, "startup_audits.html", {
        "page": "startup_audits",
        "audits": audits,
    })


@router.get("/startup-audits/{startup_id}")
def startup_audit_detail(request: Request, startup_id: int):
    c = ctx.cfg(request)
    audit = mem.get_startup_audit(c.memory_path, startup_id)
    return ctx.render(request, "startup_audit_detail.html", {
        "page": "startup_audits",
        "startup_id": startup_id,
        "audit": _summarize(audit) if audit else None,
    })
