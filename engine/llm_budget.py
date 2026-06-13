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
    def __init__(self, config, on_halt=None, on_warn=None) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._day = _utc_date()
        self._calls_today = 0
        self._cost_today = 0.0
        self._cycle_calls = 0
        self._warned_80 = False
        self._halted_notified = False
        # Optional callbacks (e.g. post a Discord WARN once). Called WITHOUT the
        # lock held so a callback can't deadlock against record()/can_spend().
        self._on_halt = on_halt
        self._on_warn = on_warn

    # ------------------------------------------------------------------
    def start_cycle(self) -> None:
        """Reset the per-cycle counter; roll the day if UTC date changed."""
        with self._lock:
            self._roll_day_locked()
            self._cycle_calls = 0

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
            max_cycle = cfg_get(self.config, "llm_max_calls_per_scan_cycle", 5)
            max_day = cfg_get(self.config, "llm_max_calls_per_day", 200)
            budget = cfg_get(self.config, "llm_daily_budget_usd", 2.00)
            if self._cycle_calls >= max_cycle:
                return False
            if self._calls_today >= max_day:
                return self._note_halt_locked()
            if self._cost_today >= budget:
                return self._note_halt_locked()
            return True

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
            budget = cfg_get(self.config, "llm_daily_budget_usd", 2.00)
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
        budget = cfg_get(self.config, "llm_daily_budget_usd", 2.00)
        return {
            "day": self._day,
            "calls_today": self._calls_today,
            "cost_today_usd": round(self._cost_today, 4),
            "daily_budget_usd": budget,
            "cycle_calls": self._cycle_calls,
            "pct_budget": round(self._cost_today / budget, 3) if budget else None,
        }
