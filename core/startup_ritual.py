"""The startup ritual — onus4's deliberate, observable wake-up sequence.

Single responsibility: orchestrate the five-step "the bot just came on" sequence
and record it. Every step is thin wiring over capabilities the rest of the system
already owns (capability census, data-source health, portfolio reassessment,
definitive decisions, auditor priming). This module contains NO prediction,
scoring, or niche logic — it iterates ``self.niches`` and calls injected
collaborators, so a third niche needs zero changes here, and the whole ritual can
be exercised from a test with stub callables (no full orchestrator required).

The orchestrator builds a ``StartupRitual`` by handing it bound methods/closures
for the four data-producing steps (census, health, pool, predict-view) plus the
memory/decision-maker/reporter it persists through; the ritual owns the control
flow, the capability-delta diffing, the portfolio rotation bookkeeping, and the
audit record assembly.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable, Optional

from config import cfg_get
from core.timefmt import now_utc
from niches.base import MarketType

log = logging.getLogger(__name__)


def _iso(dt) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class CapabilityDeltas:
    """What the system gained / lost since the last capability snapshot."""
    added: list = field(default_factory=list)
    removed: list = field(default_factory=list)


def compute_capability_deltas(current: dict,
                              last: Optional[dict]) -> CapabilityDeltas:
    """Diff two capability census dicts into flat, human-readable add/remove
    lists. Pure: no I/O, no niche knowledge — it flattens each census into a set
    of ``"key: value"`` lines and set-differences them, so the SAME diff logic
    covers data sources, niches, models, web search, credits, etc. The very first
    run (``last`` is None) reports no deltas (nothing to compare against)."""
    if not last:
        return CapabilityDeltas(added=[], removed=[])
    cur_lines = _flatten_capabilities(current)
    last_lines = _flatten_capabilities(last)
    added = sorted(cur_lines - last_lines)
    removed = sorted(last_lines - cur_lines)
    return CapabilityDeltas(added=added, removed=removed)


def _flatten_capabilities(census: dict) -> set:
    """Flatten a census dict into a set of comparable ``"key: token"`` lines.
    Lists become one line per element; scalars become one ``key: value`` line;
    nested dicts (e.g. models_by_niche) become ``key.subkey: token`` lines.
    Volatile, non-capability fields are skipped so they don't show as deltas."""
    skip = {"process_lock_acquired", "anthropic_credits_available"}
    out: set = set()
    for key, value in (census or {}).items():
        if key in skip:
            continue
        if isinstance(value, dict):
            for sub, sub_val in value.items():
                if isinstance(sub_val, (list, tuple, set)):
                    for item in sub_val:
                        out.add(f"{key}.{sub}: {item}")
                else:
                    out.add(f"{key}.{sub}: {sub_val}")
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                out.add(f"{key}: {item}")
        else:
            out.add(f"{key}: {value}")
    return out


@dataclass
class StartupAuditRecord:
    """The persisted record of one wake-up sequence. Field names mirror the
    ``startup_audits`` columns; ``save_startup_audit`` writes it and stamps
    ``startup_id`` back."""
    started_at: str = ""
    completed_at: Optional[str] = None
    duration_seconds: Optional[float] = None
    step_1_capabilities: dict = field(default_factory=dict)
    step_2_data_sources: dict = field(default_factory=dict)
    step_3_portfolio: dict = field(default_factory=dict)
    step_3b_settlement: dict = field(default_factory=dict)
    step_4_decisions: dict = field(default_factory=dict)
    step_5_audit_prime: dict = field(default_factory=dict)
    process_pid: Optional[int] = None
    notes: str = ""
    startup_id: Optional[int] = None

    def summary(self) -> str:
        """A compact one-line status for the home hero / Discord embed:
        '15 decisions made, 2 markets rotated'."""
        decisions = len((self.step_4_decisions or {}).get("decisions_made", []))
        portfolio = self.step_3_portfolio or {}
        rotated = (len(portfolio.get("unfollowed", []))
                   + len(portfolio.get("added", [])))
        return f"{decisions} decisions made, {rotated} markets rotated"


class StartupRitual:
    """Runs the five-step wake-up sequence over injected collaborators."""

    def __init__(self, *, memory, decision_maker, niches: dict, config,
                 census_fn: Callable[[], dict],
                 health_fn: Callable[[], dict],
                 pool_fn: Callable[[str], list],
                 predict_view_fn: Callable[[dict, object], Optional[dict]],
                 audit_prime_fn: Callable[[], dict],
                 settle_fn: Optional[Callable[[], dict]] = None,
                 progress_fn: Optional[Callable[[dict], None]] = None,
                 reporter=None, process_pid: Optional[int] = None) -> None:
        self.memory = memory
        self.decision_maker = decision_maker
        self.niches = niches
        self.config = config
        self._census_fn = census_fn
        self._health_fn = health_fn
        self._pool_fn = pool_fn
        self._predict_view_fn = predict_view_fn
        self._audit_prime_fn = audit_prime_fn
        self._settle_fn = settle_fn
        self._progress_fn = progress_fn
        self.reporter = reporter
        self.process_pid = process_pid

    def _progress(self, detail: dict) -> None:
        """Report ritual progress to the injected observer (the orchestrator's
        phase publisher), if any. The ritual itself stays niche/UI-agnostic — it
        just announces 'where am I now'; the observer decides what to do with it.
        Best-effort: an instrumentation failure never affects the ritual."""
        if self._progress_fn is None:
            return
        try:
            self._progress_fn(detail)
        except Exception:  # noqa: BLE001 — progress reporting is never load-bearing
            log.debug("startup ritual: progress_fn failed", exc_info=True)

    # ------------------------------------------------------------------ run
    def run(self) -> StartupAuditRecord:
        """Deliberate, observable startup sequence. Each step is recorded; an
        error in any step is logged but does not block the subsequent steps (the
        bot can run with partial capability). Runs ONCE per process start."""
        started = now_utc()
        record = StartupAuditRecord(started_at=_iso(started),
                                    process_pid=self.process_pid)
        log.info("=" * 60)
        log.info("onus4 startup ritual: beginning 5-step wake-up sequence")
        log.info("=" * 60)

        cap = cfg_get(self.config, "startup_max_duration_seconds", 180)
        steps = [
            ("step_1_capabilities", "capability census",
             self._step_capability_census),
            ("step_2_data_sources", "data source health",
             self._step_data_source_health),
            ("step_3_portfolio", "portfolio reassessment",
             self._step_portfolio_reassessment),
            ("step_3b_settlement", "reconcile resolved markets",
             self._step_settle_reconciliation),
            ("step_4_decisions", "definitive decisions",
             self._step_definitive_decisions),
            ("step_5_audit_prime", "auditor priming", self._step_audit_prime),
        ]
        for attr, name, fn in steps:
            self._progress({"step": name})
            elapsed = (now_utc() - started).total_seconds()
            if cap is not None and elapsed >= cap:
                # Over the time budget: record a partial result and stop so the
                # scheduler can start. Remaining steps run next process start.
                record.notes = (
                    f"capped at {cap}s after {elapsed:.1f}s — '{name}' and any "
                    "later steps skipped").strip()
                log.warning("startup ritual: %s", record.notes)
                break
            setattr(record, attr, self._safe_step(name, fn))

        completed = now_utc()
        record.completed_at = _iso(completed)
        record.duration_seconds = (completed - started).total_seconds()

        try:
            self.memory.save_startup_audit(record)
        except Exception:  # noqa: BLE001 — persistence failure must not crash boot
            log.exception("startup ritual: save_startup_audit failed")

        log.info("=" * 60)
        log.info("onus4 startup ritual: complete in %.1fs — %s",
                 record.duration_seconds or 0.0, record.summary())
        log.info("=" * 60)

        if self.reporter is not None:
            try:
                self.reporter.emit_startup_audit(record)
            except Exception:  # noqa: BLE001 — reporting must not crash boot
                log.exception("startup ritual: emit_startup_audit failed")
        return record

    def _niche_disabled(self, niche_name: str) -> bool:
        """True when the niche is toggled off in the persistent niche_status
        table. A missing row (or a missing table) means enabled — opt-out, not
        opt-in — so a fresh niche behaves normally. Niche-agnostic: it only reads
        the generic status table, never any niche-specific code."""
        try:
            status = self.memory.get_niche_status(niche_name)
        except Exception:  # noqa: BLE001 — a missing table ≠ a dead ritual
            return False
        return bool(status and not status.get("enabled"))

    @staticmethod
    def _safe_step(name: str, fn) -> dict:
        try:
            return fn() or {}
        except Exception as exc:  # noqa: BLE001 — one step ≠ block the rest
            log.exception("startup ritual: step '%s' failed", name)
            return {"error": str(exc)[:300]}

    # ------------------------------------------------------------- step 1
    def _step_capability_census(self) -> dict:
        """Inventory current capabilities, diff against the last snapshot, note
        deltas, and persist the new snapshot."""
        current = self._census_fn()
        last = None
        try:
            last = self.memory.get_last_shutdown_capability_snapshot()
        except Exception:  # noqa: BLE001
            last = None
        deltas = compute_capability_deltas(current, last)
        for d in deltas.added:
            log.info("startup: capability added since last run: %s", d)
        for d in deltas.removed:
            log.warning("startup: capability REMOVED since last run: %s", d)
        try:
            self.memory.save_capability_snapshot(current)
        except Exception:  # noqa: BLE001
            log.exception("startup: save_capability_snapshot failed")
        models = current.get("models_by_niche", {}) or {}
        n_models = sum(len(m) for m in models.values())
        return {
            "current": current,
            "deltas_added": deltas.added,
            "deltas_removed": deltas.removed,
            "summary": (
                f"{len(current.get('niches', []))} niches, {n_models} models, "
                f"{len(current.get('data_sources', []))} data sources, "
                f"{len(deltas.added)} new capabilities, "
                f"{len(deltas.removed)} lost capabilities"),
        }

    # ------------------------------------------------------------- step 2
    def _step_data_source_health(self) -> dict:
        if not cfg_get(self.config,
                       "startup_data_source_health_check_enabled", True):
            return {"status": "skipped"}
        return self._health_fn()

    # ------------------------------------------------------------- step 3
    def _step_portfolio_reassessment(self) -> dict:
        """For each niche, re-examine the followed list against a freshly scored
        priority pool: drop declined / below-threshold / vanished follows, then
        promote the highest-scoring un-followed candidates up to max-N. Niche-
        agnostic: it only iterates ``self.niches`` and reads scores."""
        actions = {"unfollowed": [], "added": [], "kept": []}
        if not cfg_get(self.config, "rotation_enabled", True):
            return actions
        min_score = cfg_get(self.config, "priority_min_score", 0.25)
        max_map = cfg_get(self.config, "max_predictions_per_cycle", {}) or {}
        for niche_name in self.niches:
            # Sprint 13: a disabled niche is skipped entirely here — no new
            # follows promoted, no existing follows reassessed. Its current
            # follows stay followed (so re-enabling resumes cleanly) and still
            # settle via the settlement poller, which never consults this table.
            if self._niche_disabled(niche_name):
                log.info("startup portfolio (%s): niche disabled — skipping "
                         "reassessment", niche_name)
                continue
            try:
                followed = self.memory.get_followed_markets(niche_name)
            except Exception:  # noqa: BLE001
                followed = []
            followed_ids = {r.get("market_id") for r in followed if r.get("market_id")}
            try:
                pool = list(self._pool_fn(niche_name) or [])
            except Exception:  # noqa: BLE001
                log.exception("startup portfolio: pool_fn failed for %s",
                              niche_name)
                pool = []
            pool_by_id = {c.market_id: c for c in pool}
            max_n = max_map.get(niche_name, 5)

            kept_here = 0
            for mid in followed_ids:
                scored = pool_by_id.get(mid)
                if scored is None:
                    self.memory.mark_unfollowed(
                        mid, "no longer in priority pool")
                    actions["unfollowed"].append(
                        {"market_id": mid, "niche": niche_name,
                         "reason": "no longer in priority pool"})
                    self._record_rotation(niche_name, mid, None, None, None,
                                          "dropped from portfolio (startup)")
                elif scored.market_type == MarketType.DECLINED:
                    self.memory.mark_unfollowed(mid, "market type now declined")
                    actions["unfollowed"].append(
                        {"market_id": mid, "niche": niche_name,
                         "reason": "market type now declined"})
                    self._record_rotation(niche_name, mid, scored.score, None,
                                          None, "declined market dropped (startup)")
                elif scored.score < min_score:
                    self.memory.mark_unfollowed(
                        mid, f"score {scored.score:.2f} below threshold")
                    actions["unfollowed"].append(
                        {"market_id": mid, "niche": niche_name,
                         "reason": f"score {scored.score:.2f} below threshold"})
                    self._record_rotation(niche_name, mid, scored.score, None,
                                          None, "below-threshold dropped (startup)")
                else:
                    kept_here += 1
                    actions["kept"].append(
                        {"market_id": mid, "niche": niche_name,
                         "score": scored.score})

            remaining = max(0, max_n - kept_here)
            new_candidates = [
                c for c in pool
                if c.market_id not in followed_ids
                and c.market_type != MarketType.DECLINED
                and c.score > min_score][:remaining]
            for c in new_candidates:
                self.memory.mark_following(
                    c.market_id, niche_name,
                    "higher-scoring than current portfolio")
                actions["added"].append(
                    {"market_id": c.market_id, "niche": niche_name,
                     "score": c.score,
                     "reason": "higher-scoring than current portfolio"})
                self._record_rotation(niche_name, None, None, c.market_id,
                                      c.score, "promoted into portfolio (startup)")
            log.info("startup portfolio (%s): kept %d, unfollowed %d, added %d",
                     niche_name, kept_here,
                     len([u for u in actions["unfollowed"]
                          if u["niche"] == niche_name]),
                     len(new_candidates))
        return actions

    def _record_rotation(self, niche, dropped_id, dropped_score, added_id,
                         added_score, rationale) -> None:
        try:
            self.memory.record_portfolio_rotation(
                niche=niche, dropped_market_id=dropped_id,
                dropped_market_score=dropped_score, added_market_id=added_id,
                added_market_score=added_score, rationale=rationale,
                origin="startup_ritual")
        except Exception:  # noqa: BLE001 — rotation logging is best-effort
            log.debug("startup: record_portfolio_rotation failed", exc_info=True)

    # ----------------------------------------------------------- step 3b
    def _step_settle_reconciliation(self) -> dict:
        """Reconcile any markets that resolved while the bot was offline BEFORE
        we commit fresh startup decisions — so we never burn LLM budget pricing
        a dead market. Thin wiring over an injected ``settle_fn`` (the
        orchestrator passes ``SettlementPoller.poll``)."""
        if not cfg_get(self.config, "settle_at_startup", True):
            return {"status": "skipped"}
        if self._settle_fn is None:
            return {"status": "no_settle_fn"}
        return self._settle_fn() or {}

    # ------------------------------------------------------------- step 4
    def _step_definitive_decisions(self) -> dict:
        """Force a fresh decision snapshot on every currently-followed market —
        the bot taking a position at startup using all current information. Each
        market either gets a committed decision (origin='startup_ritual') or a
        documented skip reason."""
        made: list = []
        skipped: list = []
        if not cfg_get(self.config, "startup_force_decisions", True):
            return {"decisions_made": made, "decisions_skipped": skipped}
        # Build the work plan first so progress can be reported as "done/total".
        # A disabled niche is fully inert here: no decisions, no predict pass, no
        # AI/LLM-budget consumption. Its existing follows are left untouched (they
        # still settle via the poller). This stops a disabled niche's stale
        # followed list from burning the startup LLM budget before enabled niches
        # (e.g. MLB) are reached.
        plan: list = []
        for niche_name, niche in self.niches.items():
            if self._niche_disabled(niche_name):
                log.info("startup decisions (%s): niche disabled — skipping",
                         niche_name)
                continue
            try:
                followed = self.memory.get_followed_markets(niche_name)
            except Exception:  # noqa: BLE001
                followed = []
            plan.append((niche_name, niche, followed))
        total = sum(len(followed) for _, _, followed in plan)
        done = 0
        for niche_name, niche, followed in plan:
            for row in followed:
                market_id = row.get("market_id")
                if not market_id:
                    continue
                if row.get("settled"):
                    skipped.append({"market_id": market_id,
                                    "reason": "market already settled"})
                    continue
                done += 1
                self._progress({"step": "definitive decisions",
                                "done": done, "total": total})
                try:
                    view = self._predict_view_fn(row, niche)
                except Exception:  # noqa: BLE001 — one market ≠ stop the rest
                    log.exception("startup: predict failed for %s", market_id)
                    skipped.append({"market_id": market_id,
                                    "reason": "predict failed"})
                    continue
                if view is None:
                    skipped.append({"market_id": market_id,
                                    "reason": "insufficient confidence to commit"})
                    continue
                try:
                    decision_id = self.decision_maker.commit_decision(
                        market=row, prediction=view, origin="startup_ritual")
                except Exception:  # noqa: BLE001
                    log.exception("startup: commit_decision failed for %s",
                                  market_id)
                    skipped.append({"market_id": market_id,
                                    "reason": "commit failed"})
                    continue
                if not decision_id:
                    skipped.append({"market_id": market_id,
                                    "reason": "insufficient confidence to commit"})
                    continue
                prob = float(view.get("probability") or 0.5)
                direction = "YES" if prob > 0.5 else "NO"
                made.append({"market_id": market_id, "decision_id": decision_id,
                             "niche": niche_name, "direction": direction,
                             "probability": prob})
                log.info("startup decision: %s %s p=%.3f (id=%s)",
                         market_id, direction, prob, decision_id)
        return {"decisions_made": made, "decisions_skipped": skipped}

    # ------------------------------------------------------------- step 5
    def _step_audit_prime(self) -> dict:
        if not cfg_get(self.config, "startup_audit_prime", True):
            return {"status": "disabled"}
        return self._audit_prime_fn() or {"status": "queued"}
