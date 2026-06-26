"""The AuditorAI — the self-improvement engine, run once per hour by default.

Single responsibility: examine a sample of recent predictions, identify patterns
that show the system could be doing better, and return structured Suggestions.
It does NOT modify any prediction, ledger, or niche state; it writes only to the
``improvement_suggestions`` (+ ``audit_history``) tables via the memory store.

It is a SEPARATE Anthropic call with its own prompt and its own LLM budget, so it
can never starve the prediction loop (and vice-versa). Failure posture mirrors
the prediction orchestrator: any API/parse error degrades to "recorded heuristic
findings only", logged, and the audit-history row carries the error.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from config import cfg_get
from audit.grounding import filter_grounded_payloads
from audit.prompts import (
    AUDITOR_SYSTEM_PROMPT,
    build_architecture_summary,
    build_audit_context_text,
)
from audit.sampler import find_heuristic_suggestions, select_audit_sample
from audit.tool_schemas import AUDITOR_TOOLS, AUDITOR_WEB_SEARCH_TOOL
from audit.triage import triage_suggestions
from engine.llm_client import LLMClient

log = logging.getLogger(__name__)


def _dormant_prediction_niches(niche_registry) -> set[str]:
    """Niches whose prediction ledger is frozen (their pipeline is off, so the
    rows are stale). Each niche owns the fact via ``predictions_live``; we collect
    the dormant ones so the auditor skips their dead predictions and judges them
    only by ``audit_heuristics``. Missing property or registry → nothing excluded
    (the default is 'live', the historical behavior)."""
    if not niche_registry:
        return set()
    dormant: set[str] = set()
    for name, niche in niche_registry.items():
        try:
            if not getattr(niche, "predictions_live", True):
                dormant.add(name)
        except Exception:  # noqa: BLE001 — never let this crash the cycle
            continue
    return dormant


@dataclass
class AuditCycleResult:
    audited: int = 0
    new_suggestions: int = 0
    resurfaced: int = 0
    obsoleted: int = 0
    skipped: bool = False
    empty: bool = False


class AuditorAI:
    """The self-improvement engine. Runs once per hour by default."""

    def __init__(self, anthropic_client, memory, ledger, web_search,
                 llm_budget, config, llm=None) -> None:
        self.memory = memory
        self.ledger = ledger
        self.web_search = web_search   # the controlled wrapper (audit/web_search)
        self.budget = llm_budget       # an LLMBudget dedicated to the auditor
        self.config = config
        # The shared, cache-aware model client. ``anthropic_client`` is honored
        # for back-compat (tests pass a fake here); otherwise the shared LLMClient
        # is injected, or one is built lazily. The auditor runs on the deep tier.
        self.llm = llm or LLMClient(config, client=anthropic_client)

    def run_audit_cycle(self, niches: list[str],
                        niche_registry=None) -> AuditCycleResult:
        """Execute one full audit pass. Records the cycle in audit_history. Safe
        to call from a scheduled thread — never raises (failures are caught,
        logged, and recorded on the history row)."""
        if self.budget is not None and self.budget.exhausted():
            log.info("auditor: budget reached, skipping cycle")
            return AuditCycleResult(skipped=True)

        per_niche_n = cfg_get(self.config, "audit_per_niche_n", 5)
        respect_caps = cfg_get(self.config, "audit_sample_respect_capabilities",
                               True)
        phantom_hours = cfg_get(self.config, "audit_phantom_suppression_hours", 4)
        dormant = _dormant_prediction_niches(niche_registry)
        try:
            sample = select_audit_sample(self.memory, self.ledger, niches,
                                         per_niche_n=per_niche_n,
                                         respect_capabilities=respect_caps,
                                         exclude_niches=dormant)
        except Exception:  # noqa: BLE001 — sampling must not crash the cycle
            log.exception("auditor: sampling failed")
            sample = []
        try:
            heuristics = find_heuristic_suggestions(
                self.memory, self.ledger,
                phantom_suppression_hours=phantom_hours,
                niche_registry=niche_registry,
                exclude_niches=dormant)
        except Exception:  # noqa: BLE001
            log.exception("auditor: heuristic pass failed")
            heuristics = []

        if not sample and not heuristics:
            log.info("auditor: no eligible predictions to audit this cycle")
            return AuditCycleResult(empty=True)

        audit_id = None
        if self.memory is not None:
            try:
                audit_id = self.memory.record_audit_start()
            except Exception:  # noqa: BLE001
                audit_id = None

        error = ""
        raw_suggestions: list = list(heuristics)
        obsolete_marks: list[dict] = []
        # The LLM augments the deterministic heuristics. Skip the call (heuristics
        # still land) when the budget can't cover it.
        if self.budget is None or self.budget.can_spend():
            try:
                context = self._build_audit_context(
                    sample, niches, niche_registry=niche_registry)
                ai_suggestions, obsolete_marks = self._call_auditor_ai(context)
                # Drop LLM findings that cite a source file which exists nowhere
                # in the repo — the auditor sees only prediction text, so a
                # fabricated filename (its dedupe key) would resurface forever as
                # a phantom "new" issue. Heuristic findings already cite real
                # modules and bypass this. (See audit/grounding.py.)
                grounded, dropped = filter_grounded_payloads(ai_suggestions)
                if dropped:
                    log.info("auditor: dropped %d ungrounded suggestion(s) "
                             "citing non-existent modules: %s", len(dropped),
                             [d.get("affected_module") for d in dropped][:5])
                raw_suggestions += grounded
            except Exception as exc:  # noqa: BLE001 — degrade to heuristics-only
                log.warning("auditor: AI pass failed, heuristics only: %s", exc)
                error = str(exc)

        triaged = triage_suggestions(raw_suggestions, self.memory)
        new_count = resurfaced = 0
        for s in triaged:
            try:
                self.memory.upsert_suggestion(s)
            except Exception:  # noqa: BLE001 — one bad row ≠ stop the rest
                log.exception("auditor: upsert_suggestion failed for %s",
                              s.suggestion_id)
                continue
            if s.times_resurfaced == 0:
                new_count += 1
            else:
                resurfaced += 1

        obsoleted = self._apply_obsolete_marks(obsolete_marks)

        # Stamp the audited markets so the next cycle deprioritizes them.
        if self.memory is not None and sample:
            try:
                self.memory.record_audited_markets(
                    [s.get("market_id") for s in sample])
            except Exception:  # noqa: BLE001
                pass

        if self.memory is not None and audit_id is not None:
            try:
                self.memory.record_audit_complete(
                    audit_id, sample_size=len(sample), new_suggestions=new_count,
                    resurfaced=resurfaced, obsoleted=obsoleted, error=error)
            except Exception:  # noqa: BLE001
                pass

        return AuditCycleResult(
            audited=len(sample), new_suggestions=new_count,
            resurfaced=resurfaced, obsoleted=obsoleted)

    # ------------------------------------------------------------- internals
    def _apply_obsolete_marks(self, marks: list[dict]) -> int:
        n = 0
        for mark in marks:
            sid = str(mark.get("suggestion_id", "")).strip()
            if not sid:
                continue
            existing = None
            try:
                existing = self.memory.get_suggestion(sid)
            except Exception:  # noqa: BLE001
                existing = None
            if not existing:
                continue
            try:
                self.memory.mark_suggestion_status(
                    sid, "obsolete", note=str(mark.get("reason", "")),
                    obsoleted_by="auditor")
                n += 1
            except Exception:  # noqa: BLE001
                log.exception("auditor: mark obsolete failed for %s", sid)
        return n

    def _build_audit_context(self, sample: list[dict],
                             niches: list[str],
                             niche_registry=None) -> str:
        architecture = self._architecture_summary(niches)
        open_suggestions = []
        if self.memory is not None:
            try:
                open_suggestions = [
                    {"suggestion_id": r.get("suggestion_id"),
                     "title": r.get("title"), "category": r.get("category"),
                     "severity": r.get("severity"),
                     "affected_module": r.get("affected_module"),
                     "times_resurfaced": r.get("times_resurfaced"),
                     "status": r.get("status")}
                    for r in self.memory.get_open_suggestions()[:40]]
            except Exception:  # noqa: BLE001
                open_suggestions = []
        # The heuristic findings are recomputed cheaply for the context so the
        # LLM can corroborate them (they're also recorded regardless).
        try:
            phantom_hours = cfg_get(self.config,
                                    "audit_phantom_suppression_hours", 4)
            heuristic_findings = [
                {"title": s.title, "category": s.category,
                 "severity": s.severity, "affected_niche": s.affected_niche}
                for s in find_heuristic_suggestions(
                    self.memory, self.ledger,
                    phantom_suppression_hours=phantom_hours,
                    niche_registry=niche_registry,
                    exclude_niches=_dormant_prediction_niches(niche_registry))]
        except Exception:  # noqa: BLE001
            heuristic_findings = []
        return build_audit_context_text(architecture, open_suggestions,
                                        heuristic_findings, sample)

    def _architecture_summary(self, niches: list[str]) -> dict:
        # Source names are derived from what memory has actually seen the AI
        # request — NOT from the live data-source registry — so the audit
        # package stays free of any subsystem import beyond store/ and config.
        data_sources: set[str] = set()
        if self.memory is not None:
            for niche in niches:
                try:
                    for p in self.memory.get_useful_data_patterns(niche):
                        if p.get("source_name"):
                            data_sources.add(p["source_name"])
                except Exception:  # noqa: BLE001 — best-effort context
                    continue
        models_by_niche: dict[str, list[str]] = {}
        if self.ledger is not None:
            for niche in niches:
                try:
                    rows = self.ledger.recent_predictions_with_ai(
                        niche, since=0.0, limit=200)
                    models = sorted({r.get("model_name") for r in rows
                                     if r.get("model_name")})
                    models_by_niche[niche] = models
                except Exception:  # noqa: BLE001
                    models_by_niche[niche] = []
        return build_architecture_summary(niches, sorted(data_sources),
                                          models_by_niche)

    def _call_auditor_ai(self, context: str) -> tuple[list[dict], list[dict]]:
        """One bounded auditor LLM pass. Returns (suggestion_payloads,
        obsolete_marks). Collects record_suggestion / mark_suggestion_obsolete
        tool calls across a short ack loop so the model can emit many at once."""
        max_tokens = cfg_get(self.config, "audit_max_tokens", 4000)
        # Offer the controlled web-search tool only when it's actually enabled —
        # so a deployment without web search is unaffected.
        tools = list(AUDITOR_TOOLS)
        web_on = self.web_search is not None and self.web_search.enabled()
        if web_on:
            tools = tools + [AUDITOR_WEB_SEARCH_TOOL]
        messages = [{"role": "user", "content": context}]

        suggestions: list[dict] = []
        obsolete: list[dict] = []
        api_calls = 0
        max_turns = int(cfg_get(self.config, "audit_max_turns", 4))
        for _ in range(max_turns):
            response, _ = self.llm.create(
                "audit", max_tokens=max_tokens, system=AUDITOR_SYSTEM_PROMPT,
                tools=tools, messages=messages)
            api_calls += 1
            tool_blocks = [b for b in response.content
                           if getattr(b, "type", "") == "tool_use"]
            results = []
            for block in tool_blocks:
                if block.name == "record_suggestion":
                    suggestions.append(dict(block.input or {}))
                    payload = {"recorded": True}
                elif block.name == "mark_suggestion_obsolete":
                    obsolete.append(dict(block.input or {}))
                    payload = {"recorded": True}
                elif block.name == "web_search" and web_on:
                    payload = self.web_search.search(
                        str((block.input or {}).get("query", "")),
                        {}, "auditor_verification")
                else:
                    payload = {"error": "unknown tool"}
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": json.dumps(payload, default=str)[:4000]})
            if response.stop_reason != "tool_use" or not tool_blocks:
                break
            # Ack every tool call so the model can continue emitting more.
            messages.append({"role": "assistant", "content": response.content})
            messages.append({"role": "user", "content": results})

        if self.budget is not None:
            per = cfg_get(self.config, "audit_est_cost_per_call_usd",
                          cfg_get(self.config, "llm_est_cost_per_call_usd", 0.01))
            self.budget.record(per * api_calls)
        return suggestions, obsolete
