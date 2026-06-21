"""Control panel — the action surface. Every control writes a row to
``dashboard_commands``; the orchestrator applies it within ~10s. Nothing here
touches orchestrator state directly."""

from __future__ import annotations

from typing import Optional
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request

from dashboard.data import commands as cmd
from dashboard.data import memory_reader as mem
from dashboard.routes import _common as ctx

router = APIRouter()

# command_type -> the param keys it consumes from the form. Anything else is
# ignored, so a stray field can't smuggle params into a command.
_PARAM_KEYS = {
    "toggle_niche": ("niche", "enabled"),
    "set_niche_enabled": ("niche", "enabled", "reason", "notes"),
    "set_llm_daily_budget": ("usd",),
    "reset_llm_cycle": (),
    "force_discovery": ("niche",),
    "force_prioritization": ("niche",),
    "reevaluate_market": ("market_id",),
    "reevaluate_followed": ("niche",),
    "pause_orchestrator": (),
    "resume_orchestrator": (),
    "run_audit_now": (),
    "rerun_bootstrap": ("niche", "capability", "weeks"),
    "reset_circuit_breaker": (),
    "reset_niche_memory": ("niche", "scope"),
}


@router.get("/control")
def control_page(request: Request):
    c = ctx.cfg(request)
    snap = mem.get_system_state(c.memory_path) or {}
    niches = ctx.niche_names(c)
    memory_summaries = {n: mem.get_niche_memory_summary(c.memory_path, n)
                        for n in niches}
    return ctx.render(request, "control.html", {
        "page": "control",
        "niches": niches,
        "snapshot": snap,
        "guardian": snap.get("guardian", {}) or {},
        "budget": snap.get("llm_budget", {}) or {},
        "paused": bool(snap.get("paused")),
        "disabled_niches": snap.get("disabled_niches", []) or [],
        "niche_statuses": mem.list_niche_statuses(c.memory_path),
        "memory_summaries": memory_summaries,
        "recent": cmd.get_recent_commands(c.memory_path, limit=15),
    })


def _coerce(key: str, value: Optional[str]):
    if value is None:
        return None
    if key == "enabled":
        return str(value).lower() in ("1", "true", "on", "yes")
    if key == "usd":
        try:
            return float(value)
        except ValueError:
            return value
    if key == "weeks":
        try:
            return int(value)
        except ValueError:
            return value
    return value


@router.post("/control/command")
async def submit(request: Request):
    """Queue one command and render a small result fragment (HTMX target). The
    page also live-polls the recent-commands list for the applied/failed flip.

    The urlencoded body is parsed directly (as HTMX sends it) so the dashboard
    needs no python-multipart dependency."""
    c = ctx.cfg(request)
    body = (await request.body()).decode("utf-8", "replace")
    form = dict(parse_qsl(body, keep_blank_values=True))
    command_type = str(form.get("command_type", ""))
    raw = {k: form.get(k) for k in
           ("niche", "enabled", "usd", "market_id", "capability", "weeks",
            "reason", "notes", "scope")}
    keys = _PARAM_KEYS.get(command_type, ())
    params = {k: _coerce(k, raw.get(k)) for k in keys if raw.get(k) is not None}

    result = {"command_type": command_type, "params": params}
    try:
        cid = cmd.submit_command(c.memory_path, command_type, params)
        result.update({"ok": True, "id": cid,
                       "message": f"queued — orchestrator applies within ~10s"})
    except cmd.UnknownCommand:
        result.update({"ok": False, "message": f"unknown command {command_type}"})
    except Exception as exc:  # noqa: BLE001 — surface the failure to the user
        result.update({"ok": False, "message": str(exc)})

    return ctx.render(request, "components/command_result.html",
                      {"result": result})
