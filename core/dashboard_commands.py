"""Dashboard command handlers — the orchestrator-side of the Sprint 8 write-back.

The dashboard never mutates orchestrator state directly. It writes a row into
``dashboard_commands`` (see ``dashboard/data/commands.py``); the orchestrator
polls that table every ~10s (``Orchestrator._poll_dashboard_commands``) and
dispatches each pending row here.

Single responsibility: validate one command's params and apply it by calling the
orchestrator's *existing public methods / module APIs* — never by reaching into
niche or guardian internals. Each handler does ONE thing and returns a short
human-readable result message (surfaced in the dashboard's activity ticker).

Adding a command = one handler function + one entry in ``COMMAND_HANDLERS``. The
poller treats anything not in the registry as a rejected command (logged), so an
unknown or malformed command can never put the bot in an undefined state.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


class DashboardCommandError(Exception):
    """A command failed validation (bad/unknown params, unknown niche). The
    poller marks the row 'rejected' rather than 'failed' — it's a client error,
    not an orchestrator fault."""


# --------------------------------------------------------------- validation
def _require(params: dict, key: str):
    if key not in params or params[key] in (None, ""):
        raise DashboardCommandError(f"missing required param: {key!r}")
    return params[key]


def _known_niche(orch, params: dict) -> str:
    niche = str(_require(params, "niche"))
    if niche not in orch.niches:
        raise DashboardCommandError(
            f"unknown niche {niche!r}; available: {sorted(orch.niches)}")
    return niche


# ------------------------------------------------------------------ handlers
def _set_niche_enabled(orch, params: dict) -> str:
    """Sprint 13: persist a niche on/off toggle (niche_status table) AND mirror it
    into the in-session disabled set so the scan loop honors it immediately. A
    disabled niche stops being scanned/reassessed but its followed markets keep
    settling — the settlement poller never reads the toggle."""
    niche = _known_niche(orch, params)
    enabled = params.get("enabled", True)
    if not isinstance(enabled, bool):
        raise DashboardCommandError("'enabled' must be a boolean")
    reason = str(params.get("reason", "") or "")
    notes = str(params.get("notes", "") or "")
    orch.memory.set_niche_enabled(niche, enabled, reason=reason, notes=notes)
    if enabled:
        orch._disabled_niches.discard(niche)
        return f"niche {niche} enabled"
    orch._disabled_niches.add(niche)
    return (f"niche {niche} disabled (scans skipped; existing followed markets "
            f"still settle)")


def _toggle_niche(orch, params: dict) -> str:
    """Backward-compatible alias for the pre-Sprint-13 in-session-only toggle.
    Now persists through the same niche_status path as ``set_niche_enabled`` so a
    toggle survives a restart."""
    return _set_niche_enabled(orch, params)


def _set_llm_daily_budget(orch, params: dict) -> str:
    raw = _require(params, "usd")
    try:
        usd = float(raw)
    except (TypeError, ValueError):
        raise DashboardCommandError(f"'usd' must be a number, got {raw!r}")
    if usd < 0:
        raise DashboardCommandError("'usd' must be >= 0")
    orch.config.llm_daily_budget_usd = usd
    return f"LLM daily budget set to ${usd:.2f}"


def _reset_llm_cycle(orch, params: dict) -> str:
    orch.llm_budget.start_cycle()
    return "LLM cycle counter reset"


def _force_discovery(orch, params: dict) -> str:
    # Discovery runs across all niches via the coordinator; validate the niche
    # so a typo is rejected rather than silently running everything.
    niche = _known_niche(orch, params)
    discovered = orch._discovery_pass()
    return (f"discovery re-run; {niche} now has "
            f"{len(discovered.get(niche, []))} discovered markets")


def _force_prioritization(orch, params: dict) -> str:
    niche = _known_niche(orch, params)
    markets = orch._prioritized_markets(niche, orch.niches[niche])
    return f"prioritization re-run for {niche}: {len(markets)} markets selected"


def _reevaluate_market(orch, params: dict) -> str:
    market_id = str(_require(params, "market_id"))
    if orch.memory.get_market(market_id) is None:
        raise DashboardCommandError(f"unknown market_id {market_id!r}")
    orch._repredict_market(market_id)
    return f"re-evaluated market {market_id}"


def _reevaluate_followed(orch, params: dict) -> str:
    niche = _known_niche(orch, params)
    n = len(orch.memory.get_followed_markets(niche))
    orch._repredict_followed(niche)
    return f"re-evaluated {n} followed {niche} market(s)"


def _pause_orchestrator(orch, params: dict) -> str:
    orch._paused = True
    return "orchestrator paused (scans skipped until resumed)"


def _resume_orchestrator(orch, params: dict) -> str:
    orch._paused = False
    return "orchestrator resumed"


def _run_audit_now(orch, params: dict) -> str:
    """Trigger the self-improvement audit immediately (off the scheduler thread).
    Lets the operator audit after the last game and shut down without waiting for
    the nightly run."""
    orch.trigger_audit_now()
    return "audit started (runs in the background; suppresses tonight's auto-run)"


def _rerun_bootstrap(orch, params: dict) -> str:
    niche = _known_niche(orch, params)
    capability = str(_require(params, "capability"))
    obj = orch.niches[niche]
    if capability == "chess_player_resolver":
        if not hasattr(obj, "bootstrap_player_handles"):
            raise DashboardCommandError(
                f"{niche} has no player-handle bootstrap")
        result = obj.bootstrap_player_handles()
        if result.get("status") == "complete":
            orch.mark_capability_added("chess_player_resolver", niche)
        return (f"player-handle bootstrap {result.get('status', 'done')}: "
                f"+{result.get('added', 0)} new, "
                f"{result.get('total_cached', 0)} total cached")
    if capability == "chess_titled_tuesday":
        if not hasattr(obj, "backfill_titled_tuesday"):
            raise DashboardCommandError(f"{niche} has no TT backfill")
        weeks = int(params.get("weeks", 52))
        n = obj.backfill_titled_tuesday(weeks=weeks)
        if n:
            orch.mark_capability_added("chess_titled_tuesday", niche)
        return f"re-ran Titled Tuesday backfill: {n} events"
    raise DashboardCommandError(f"unknown capability {capability!r}")


def _reset_circuit_breaker(orch, params: dict) -> str:
    # The same deliberate, logged reset the CLI 'reset-breaker' command runs.
    orch.guardian.reset_breaker()
    return "circuit breaker reset"


def _reset_niche_memory(orch, params: dict) -> str:
    """Wipe a niche's learned memory — the same scoped reset the CLI
    'reset-memory' command runs, applied through the memory maintenance repo.
    ``scope`` is 'learned' (ratings/learnings/caches; default) or 'all' (also
    calibration history + series classifications)."""
    niche = _known_niche(orch, params)
    scope = str(params.get("scope", "learned"))
    try:
        deleted = orch.memory.maintenance.reset_niche_memory(niche, scope)
    except ValueError as exc:
        raise DashboardCommandError(str(exc))
    total = sum(deleted.values())
    return f"reset '{scope}' memory for {niche}: {total} rows cleared"


def _purge_niche(orch, params: dict) -> str:
    """HARD wipe a niche across memory + ledger + niche-owned tables — a complete
    fresh start (discovered markets, predictions, decisions, capabilities, the
    ledger track record, and for MLB the player/ticker stores). Irreversible, so
    it requires an explicit ``confirm=True`` param (the dashboard surfaces a
    typed confirmation). Delegates to ``core.niche_wipe.wipe_niche``."""
    from core.niche_wipe import wipe_niche
    niche = _known_niche(orch, params)
    if params.get("confirm") is not True:
        raise DashboardCommandError(
            "purge_niche is irreversible; pass confirm=true to proceed")
    report = wipe_niche(orch.memory, getattr(orch, "ledger", None), niche)
    total = sum(sum(part.values()) for part in report.values() if part)
    return f"purged ALL {niche} state across stores: {total} rows cleared"


# Sprint 9: the dashboard's /improvements triage. The auditor writes
# suggestions; the operator marks them in_progress/applied/dismissed/obsolete
# from the dashboard, which lands here as a command and persists via the memory
# store (the single mutate path — the dashboard never writes the table itself).
_SUGGESTION_STATUSES = {"open", "in_progress", "applied", "dismissed", "obsolete"}


def _update_suggestion_status(orch, params: dict) -> str:
    sid = str(_require(params, "suggestion_id"))
    status = str(_require(params, "status"))
    if status not in _SUGGESTION_STATUSES:
        raise DashboardCommandError(
            f"unknown status {status!r}; allowed: {sorted(_SUGGESTION_STATUSES)}")
    if orch.memory.get_suggestion(sid) is None:
        raise DashboardCommandError(f"unknown suggestion_id {sid!r}")
    orch.memory.mark_suggestion_status(
        sid, status, note=params.get("note", ""),
        fixed_in_commit=params.get("fixed_in_commit", ""),
        obsoleted_by="operator")
    return f"suggestion {sid} marked {status}"


def _bulk_update_suggestion_status(orch, params: dict) -> str:
    """Sprint 12 §C: apply one status (+ optional reason / fixed_in_commit) to a
    set of suggestions selected on the index page. Thin loop over the SAME memory
    helper the single-suggestion path uses — no triage logic of its own. Unknown
    ids are skipped (reported), never fatal, so one stale selection can't reject
    the whole batch."""
    ids = _require(params, "suggestion_ids")
    if isinstance(ids, str):
        ids = [i for i in ids.split(",") if i]
    if not isinstance(ids, list) or not ids:
        raise DashboardCommandError("'suggestion_ids' must be a non-empty list")
    status = str(_require(params, "status"))
    if status not in _SUGGESTION_STATUSES:
        raise DashboardCommandError(
            f"unknown status {status!r}; allowed: {sorted(_SUGGESTION_STATUSES)}")
    note = params.get("note", "")
    fixed_in_commit = params.get("fixed_in_commit", "")
    applied = 0
    skipped: list[str] = []
    for raw in ids:
        sid = str(raw)
        if orch.memory.get_suggestion(sid) is None:
            skipped.append(sid)
            continue
        orch.memory.mark_suggestion_status(
            sid, status, note=note, fixed_in_commit=fixed_in_commit,
            obsoleted_by="operator")
        applied += 1
    msg = f"{applied} suggestion(s) marked {status}"
    if skipped:
        msg += f" ({len(skipped)} unknown skipped)"
    return msg


COMMAND_HANDLERS = {
    "toggle_niche": _toggle_niche,
    "set_niche_enabled": _set_niche_enabled,
    "set_llm_daily_budget": _set_llm_daily_budget,
    "reset_llm_cycle": _reset_llm_cycle,
    "force_discovery": _force_discovery,
    "force_prioritization": _force_prioritization,
    "reevaluate_market": _reevaluate_market,
    "reevaluate_followed": _reevaluate_followed,
    "pause_orchestrator": _pause_orchestrator,
    "resume_orchestrator": _resume_orchestrator,
    "run_audit_now": _run_audit_now,
    "rerun_bootstrap": _rerun_bootstrap,
    "reset_circuit_breaker": _reset_circuit_breaker,
    "reset_niche_memory": _reset_niche_memory,
    "purge_niche": _purge_niche,
    "update_suggestion_status": _update_suggestion_status,
    "bulk_update_suggestion_status": _bulk_update_suggestion_status,
}


def apply_dashboard_command(orch, command_type: str, params: dict) -> str:
    """Dispatch ONE command to its handler. Raises ``DashboardCommandError`` for
    an unknown command type or failed validation; lets other exceptions
    propagate so the poller can mark the row 'failed' with the message."""
    handler = COMMAND_HANDLERS.get(command_type)
    if handler is None:
        raise DashboardCommandError(f"unknown command type: {command_type!r}")
    return handler(orch, dict(params or {}))
