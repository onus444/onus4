"""The /improvements page — the self-improvement queue (Sprint 9 §8).

A top-level page that lists the auditor's suggestions, lets the operator triage
them (in_progress / applied / dismissed / obsolete), and shows the evidence that
triggered each. Reads only the read-only data layer (``improvements_reader``) and
``audit/suggestion`` for the category/severity vocabulary — no engine, discovery,
or niche imports. Triage actions are written through the command queue (the same
single-writer surface every other control uses), never directly to the table.
"""

from __future__ import annotations

from typing import Optional
from urllib.parse import parse_qsl

from fastapi import APIRouter, Query, Request

from audit.suggestion import SUGGESTION_CATEGORIES, SUGGESTION_STATUSES
from dashboard.data import commands as cmd
from dashboard.data import improvements_reader as imp
from dashboard.routes import _common as ctx

router = APIRouter()

# Severity → palette class (1 gray, 2 blue, 3 amber, 4 orange, 5 red).
SEVERITY_CLASS = {1: "sev-1", 2: "sev-2", 3: "sev-3", 4: "sev-4", 5: "sev-5"}


@router.get("/improvements")
def improvements_index(request: Request,
                       status: str = Query("open"),
                       niche: Optional[str] = Query(None),
                       category: Optional[str] = Query(None),
                       severity: Optional[int] = Query(None)):
    """Top-level page showing suggestions, sorted by priority."""
    c = ctx.cfg(request)
    min_sev = int(severity) if severity else 1
    suggestions = imp.get_suggestions(c.memory_path, status=status, niche=niche,
                                      category=category, min_severity=min_sev,
                                      limit=300)
    return ctx.render(request, "improvements.html", {
        "page": "improvements",
        "suggestions": suggestions,
        "counts": imp.get_counts(c.memory_path),
        "last_audit": imp.get_last_audit(c.memory_path),
        "audit_schedule": _audit_schedule(request),
        "filters": {"status": status, "niche": niche, "category": category,
                    "severity": severity},
        "niches": ctx.niche_names(c),
        "categories": list(SUGGESTION_CATEGORIES),
        "severity_class": SEVERITY_CLASS,
    })


@router.get("/improvements/{suggestion_id}")
def improvement_detail(request: Request, suggestion_id: str):
    """Full detail page for one suggestion: evidence markets, full description,
    draft Cursor prompt with copy-to-clipboard, and status controls."""
    c = ctx.cfg(request)
    suggestion = imp.get_suggestion(c.memory_path, suggestion_id)
    return ctx.render(request, "improvement_detail.html", {
        "page": "improvements",
        "suggestion": suggestion,
        "severity_class": SEVERITY_CLASS,
        "statuses": list(SUGGESTION_STATUSES),
    })


@router.post("/api/improvements/{suggestion_id}/status")
async def update_improvement_status(request: Request, suggestion_id: str):
    """Queue a status change. Writes a row to dashboard_commands so the
    orchestrator persists it (the dashboard reflects it optimistically). Body is
    urlencoded (HTMX), parsed directly so no python-multipart dependency."""
    c = ctx.cfg(request)
    body = (await request.body()).decode("utf-8", "replace")
    form = dict(parse_qsl(body, keep_blank_values=True))
    status = str(form.get("status", "")).strip()
    note = str(form.get("note", "")).strip()
    fixed_in_commit = str(form.get("fixed_in_commit", "")).strip()

    result = {"suggestion_id": suggestion_id, "status": status}
    if status not in SUGGESTION_STATUSES:
        result.update({"ok": False, "message": f"invalid status {status!r}"})
        return ctx.render(request, "components/improvement_status.html",
                          {"result": result})
    params = {"suggestion_id": suggestion_id, "status": status, "note": note,
              "fixed_in_commit": fixed_in_commit}
    try:
        cid = cmd.submit_command(c.memory_path, "update_suggestion_status",
                                 params)
        result.update({"ok": True, "id": cid,
                       "message": f"marked {status} — applied within ~10s"})
    except Exception as exc:  # noqa: BLE001 — surface the failure
        result.update({"ok": False, "message": str(exc)})
    return ctx.render(request, "components/improvement_status.html",
                      {"result": result})


@router.post("/api/improvements/bulk")
async def bulk_update_improvements(request: Request):
    """Queue a bulk status change for the checkbox selection on the index page.
    A thin controller: it parses the selection, validates the status, and submits
    ONE ``bulk_update_suggestion_status`` command — the orchestrator's existing
    triage handler does the per-suggestion writes (no triage logic duplicated
    here). Body is urlencoded (HTMX) with repeated ``suggestion_ids`` fields."""
    c = ctx.cfg(request)
    body = (await request.body()).decode("utf-8", "replace")
    pairs = parse_qsl(body, keep_blank_values=True)
    ids = [v for k, v in pairs if k == "suggestion_ids" and v]
    form = dict(pairs)
    status = str(form.get("status", "")).strip()
    note = str(form.get("note", "")).strip()
    fixed_in_commit = str(form.get("fixed_in_commit", "")).strip()

    result = {"count": len(ids), "status": status}
    if status not in SUGGESTION_STATUSES:
        result.update({"ok": False, "message": f"invalid status {status!r}"})
        return ctx.render(request, "components/improvement_status.html",
                          {"result": result})
    if not ids:
        result.update({"ok": False, "message": "no suggestions selected"})
        return ctx.render(request, "components/improvement_status.html",
                          {"result": result})
    params = {"suggestion_ids": ids, "status": status, "note": note,
              "fixed_in_commit": fixed_in_commit}
    try:
        cid = cmd.submit_command(c.memory_path, "bulk_update_suggestion_status",
                                 params)
        result.update({"ok": True, "id": cid,
                       "message": f"{len(ids)} marked {status} — "
                                  "applied within ~10s"})
    except Exception as exc:  # noqa: BLE001 — surface the failure
        result.update({"ok": False, "message": str(exc)})
    return ctx.render(request, "components/improvement_status.html",
                      {"result": result})


def _audit_schedule(request) -> dict:
    """How the audit is scheduled, for the hero panel. The auditor now runs ONCE
    nightly (after games settle) plus on demand — not on an interval — so the
    page shows the nightly hour instead of a cadence countdown."""
    from dashboard.data import memory_reader as mem
    snap = mem.get_system_state(ctx.cfg(request).memory_path) or {}
    try:
        hour = int(snap.get("audit_daily_run_hour_ct") or 23)
    except (TypeError, ValueError):
        hour = 23
    label_h = hour - 12 if hour > 12 else (hour or 12)
    suffix = "AM" if hour < 12 else "PM"
    return {"label": f"nightly (~{label_h} {suffix} CT)",
            "last_date": snap.get("last_audit_date")}
