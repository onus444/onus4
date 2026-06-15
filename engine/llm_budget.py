"""Shared LLM rate-limit / spend tracker — the Sprint 4 credit-burn guard.

One instance is shared by the discovery series-classifier and the per-prediction
AI orchestrator. It enforces three ceilings from config:

  * ``llm_max_calls_per_scan_cycle`` — a per-cycle safety net.
  * ``llm_max_calls_per_day``        — a hard daily call cap.
  * ``llm_daily_budget_usd``         — a soft dollar cap (warn at 80%, halt new
                                        calls at 100%).

When any ceiling is reached, ``can_spend()`` returns False and callers degrade
gracefully (quant-only predictions, keyword-only discovery). The tracker is
deliberately approximate: ``record(est_cost)`` accumulates an estimate per call;
exact spend is reconciled by the provider. Day rollover is by UTC date.

Thread-safe: a scan loop and the settlement poller may both touch it.
"""

from __future__ import annotations

import logging
import threading
import time

from config import cfg_get

log = logging.getLogger(__name__)


def _utc_date() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


class LLMBudget:
    """Tracks spend against a NAMED set of config ceilings.

    The default keys are the shared prediction/discovery budget. Sprint 9 adds a
    second, fully isolated instance for the hourly auditor by pointing it at the
    ``audit_*`` config keys — two instances never share counters, so exhausting
    one can't affect the other (the budget-isolation invariant)."""

    def __init__(self, config, on_halt=None, on_warn=None, *,
                 budget_key: str = "llm_daily_budget_usd",
                 calls_day_key: str = "llm_max_calls_per_day",
                 calls_cycle_key: str = "llm_max_calls_per_scan_cycle",
                 startup_cycle_key: str = "llm_startup_budget_calls",
                 default_budget: float = 2.00,
                 default_calls_day: int = 200,
                 default_calls_cycle: int = 5,
                 default_startup_cycle: int = 60) -> None:
        self.config = config
        # Which config attribute each ceiling reads from. Defaulted so existing
        # callers (the prediction budget) keep their exact behavior.
        self._budget_key = budget_key
        self._calls_day_key = calls_day_key
        self._calls_cycle_key = calls_cycle_key
        self._startup_cycle_key = startup_cycle_key
        self._default_budget = default_budget
        self._default_calls_day = default_calls_day
        self._default_calls_cycle = default_calls_cycle
        self._default_startup_cycle = default_startup_cycle
        self._lock = threading.Lock()
        self._day = _utc_date()
        self._calls_today = 0
        self._cost_today = 0.0
        self._cycle_calls = 0
        # When set, overrides the per-cycle ceiling for the current cycle (used
        # by the one-time startup burst). None = use the steady-state cycle cap.
        self._cycle_cap_override: int | None = None
        self._warned_80 = False
        self._halted_notified = False
        # Optional callbacks (e.g. post a Discord WARN once). Called WITHOUT the
        # lock held so a callback can't deadlock against record()/can_spend().
        self._on_halt = on_halt
        self._on_warn = on_warn

    # ------------------------------------------------------------------
    def start_cycle(self) -> None:
        """Reset the per-cycle counter to the steady-state cap; roll the day if
        the UTC date changed. Clears any startup override from a prior burst."""
        with self._lock:
            self._roll_day_locked()
            self._cycle_calls = 0
            self._cycle_cap_override = None

    def start_startup_cycle(self) -> None:
        """Reset the per-cycle counter and raise its ceiling to the one-time
        startup allowance. The startup ritual commits decisions across every
        enabled niche in a single burst, so it gets a higher per-cycle cap than
        a steady-state scan; the daily call and dollar caps still apply
        unchanged. The next ``start_cycle()`` clears the override."""
        with self._lock:
            self._roll_day_locked()
            self._cycle_calls = 0
            self._cycle_cap_override = int(cfg_get(
                self.config, self._startup_cycle_key,
                self._default_startup_cycle))

    def _roll_day_locked(self) -> None:
        today = _utc_date()
        if today != self._day:
            self._day = today
            self._calls_today = 0
            self._cost_today = 0.0
            self._warned_80 = False
            self._halted_notified = False

    def can_spend(self) -> bool:
        """True when another LLM call is within all ceilings."""
        with self._lock:
            self._roll_day_locked()
            max_cycle = (self._cycle_cap_override
                         if self._cycle_cap_override is not None
                         else cfg_get(self.config, self._calls_cycle_key,
                                      self._default_calls_cycle))
            max_day = cfg_get(self.config, self._calls_day_key,
                              self._default_calls_day)
            budget = cfg_get(self.config, self._budget_key,
                             self._default_budget)
            if self._cycle_calls >= max_cycle:
                return False
            if self._calls_today >= max_day:
                return self._note_halt_locked()
            if self._cost_today >= budget:
                return self._note_halt_locked()
            return True

    def exhausted(self) -> bool:
        """True when the DAILY ceilings (calls or dollars) are spent — the
        cycle-level safety net is ignored, since the auditor runs one logical
        pass per cycle and asks this at the top of that pass. Used by the
        AuditorAI to skip a whole cycle cleanly."""
        with self._lock:
            self._roll_day_locked()
            max_day = cfg_get(self.config, self._calls_day_key,
                              self._default_calls_day)
            budget = cfg_get(self.config, self._budget_key,
                             self._default_budget)
            return self._calls_today >= max_day or self._cost_today >= budget

    def _note_halt_locked(self) -> bool:
        fire = self._on_halt is not None and not self._halted_notified
        self._halted_notified = True
        if fire:
            cb, status = self._on_halt, self._status_locked()
            # Release the lock around the callback.
            self._lock.release()
            try:
                cb(status)
            finally:
                self._lock.acquire()
        return False

    def record(self, est_cost: float = 0.0) -> None:
        """Account for one LLM call just made."""
        warn_cb = None
        warn_status = None
        with self._lock:
            self._roll_day_locked()
            self._cycle_calls += 1
            self._calls_today += 1
            self._cost_today += float(est_cost or 0.0)
            budget = cfg_get(self.config, self._budget_key, self._default_budget)
            if (not self._warned_80 and budget > 0
                    and self._cost_today >= 0.8 * budget):
                self._warned_80 = True
                warn_cb, warn_status = self._on_warn, self._status_locked()
        if warn_cb is not None:
            warn_cb(warn_status)

    # ------------------------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> dict:
        budget = cfg_get(self.config, self._budget_key, self._default_budget)
        return {
            "day": self._day,
            "calls_today": self._calls_today,
            "cost_today_usd": round(self._cost_today, 4),
            "daily_budget_usd": budget,
            "cycle_calls": self._cycle_calls,
            "pct_budget": round(self._cost_today / budget, 3) if budget else None,
        }
