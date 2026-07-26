"""Weekly hypothesis notes — the LLM reads the learning tables, and SUGGESTS.

Single responsibility: once a week, hand the stored learning reports (each
sport's attribution report + data audit) to the LLM and post its 2-4 concrete,
testable improvement hypotheses to the SYSTEM Discord channel — ideas for the
OPERATOR's judgment ("misses cluster where gamelogs are short AND the line
came from fallback — consider X"). This module is quarantined by design:
nothing it produces is ever wired into pricing, factors, data wiring, or any
flag — its entire output surface is one operator-facing embed.

Lives engine-side because the orchestrator owns the LLM client; degrades
silently (week NOT consumed) when the LLM is unavailable, the budget is
spent, or nothing has settled yet.
"""

from __future__ import annotations

import datetime
import json
import logging

from config import cfg_get

log = logging.getLogger(__name__)

STATE_KEY = "hypothesis_notes_state"
_PERIOD_DAYS = 7
_SPORTS = ("mlb", "wnba", "epl")
_MAX_TOKENS = 700
_DESC_LIMIT = 3900

_SYSTEM = (
    "You are the modeling copilot for a sports prop-prediction engine. You are "
    "given, per sport, the engine's own learning tables: the FACTOR report "
    "(each model signal's realized vs forecast call hit rate where it fired, "
    "with verdicts), the MISS taxonomy (projection vs line misses, near vs "
    "blowout), and the DATA audit (per data layer: hit rate with vs without "
    "it, and how often misses were missing it vs hits). Write 2-4 concrete, "
    "testable hypotheses about what to investigate or improve next, for the "
    "human operator. Each: one short paragraph — the observation (cite the "
    "numbers), the hypothesis, and a specific check or change to try. Plain "
    "language. Never propose changing live pricing directly; these are "
    "research leads. If the tables are too thin to say anything real, say "
    "exactly that in one sentence.")


def due_hypothesis_notes(memory, config, llm, now=None) -> dict | None:
    """The weekly notes embed for the system channel, or None (not due, no
    LLM, budget out, nothing settled, or the call failed). The week is only
    consumed when a post is actually produced. Never raises."""
    if memory is None or llm is None \
            or not cfg_get(config, "hypothesis_notes_enabled", True):
        return None
    try:
        system = memory.system
        from core.timefmt import now_utc, to_central
        today = to_central(now or now_utc()).date()
        last = (system.get_system_state(STATE_KEY) or {}).get("last_date_ct")
        if last and (today - datetime.date.fromisoformat(str(last))).days \
                < _PERIOD_DAYS:
            return None
        tables = _tables(system)
        if not tables:
            return None                     # nothing settled anywhere yet
        text = _ask(llm, tables)
        if not text:
            return None
        system.set_system_state(STATE_KEY,
                                {"last_date_ct": today.isoformat()})
        return {"title": f"🧪 weekly hypothesis notes — {today.isoformat()}",
                "description": text[:_DESC_LIMIT]}
    except Exception:  # noqa: BLE001 — suggestions never touch the scan
        log.exception("hypothesis notes failed")
        return None


def _tables(system) -> dict:
    """The compact per-sport learning tables — only sports with a settled
    sample contribute."""
    out: dict = {}
    for sport in _SPORTS:
        attr = system.get_system_state(f"{sport}_attribution") or {}
        data = system.get_system_state(f"{sport}_data_audit") or {}
        if not int(attr.get("settled") or 0):
            continue
        out[sport] = {
            "factors": attr.get("factors") or [],
            "misses": attr.get("misses") or {},
            "dampeners_earned": attr.get("dampeners") or {},
            "data_layers": data.get("layers") or [],
        }
    return out


def _ask(llm, tables: dict) -> str | None:
    """One bounded LLM call; the plain-text notes, or None on any failure."""
    try:
        response, _model = llm.create(
            "hypothesis", max_tokens=_MAX_TOKENS, system=_SYSTEM, cache=False,
            messages=[{"role": "user", "content":
                       json.dumps(tables, default=str)}])
        text = "".join(getattr(b, "text", "") or ""
                       for b in (getattr(response, "content", None) or []))
        return text.strip() or None
    except Exception:  # noqa: BLE001 — a failed call just tries next scan
        log.exception("hypothesis notes: llm call failed")
        return None
