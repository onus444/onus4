"""Monthly API credit budget — the graceful-degradation guard for metered feeds.

Single responsibility: answer "may this metered source spend N more credits this
calendar month?" and remember what it has spent, so a free-tier source (e.g. The
Odds API, 500 credits/month) stops calling BEFORE it overruns and starts again
on its own when the month rolls over. No business logic about WHAT to fetch — only
the count and the ceiling.

Backed by the durable ``api_credit_usage`` table via ``memory.api_credits`` when
memory is wired; falls back to a process-local counter otherwise (unit tests, ad-
hoc use) so a source is always usable, just non-persistent without a store.
"""

from __future__ import annotations

import threading
import time


def current_period() -> str:
    """The current calendar month as ``YYYY-MM`` (UTC) — the budget key. A new
    month is a new key, which is what makes the budget self-reset."""
    return time.strftime("%Y-%m", time.gmtime())


class MonthlyCreditBudget:
    def __init__(self, source_name: str, budget: int, memory=None) -> None:
        self.source_name = source_name
        self.budget = int(budget) if budget else 0
        self._repo = getattr(memory, "api_credits", None) \
            if memory is not None else None
        # Process-local fallback when no store is wired.
        self._local: dict[str, int] = {}
        self._lock = threading.Lock()

    def used(self) -> int:
        period = current_period()
        if self._repo is not None:
            try:
                return int(self._repo.get_used(self.source_name, period))
            except Exception:  # noqa: BLE001 — a metering miss must not crash a fetch
                return self._local.get(period, 0)
        return self._local.get(period, 0)

    def remaining(self) -> int:
        if self.budget <= 0:
            return 0
        return max(0, self.budget - self.used())

    def can_spend(self, credits: int = 1) -> bool:
        """True when at least ``credits`` remain in this month's budget. A
        non-positive budget means the source is effectively disabled."""
        if self.budget <= 0:
            return False
        return self.used() + max(0, int(credits)) <= self.budget

    def record(self, credits: int, remaining: int | None = None) -> int:
        """Charge ``credits`` against this month and return the new monthly
        total. ``remaining`` is the provider-reported header value, stored for
        observability only."""
        credits = max(0, int(credits or 0))
        period = current_period()
        if self._repo is not None:
            try:
                return int(self._repo.add_used(self.source_name, period,
                                               credits, remaining))
            except Exception:  # noqa: BLE001 — degrade to the local counter
                pass
        with self._lock:
            self._local[period] = self._local.get(period, 0) + credits
            return self._local[period]

    def snapshot(self) -> dict:
        """``{source, period, used, remaining, budget}`` for the dashboard."""
        used = self.used()
        return {"source": self.source_name, "period": current_period(),
                "used": used, "remaining": max(0, self.budget - used),
                "budget": self.budget}
