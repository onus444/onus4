"""Several metered API keys, spent in a deliberate order.

Single responsibility: hold a provider's keys — each with its own monthly
allowance and its own counter — and answer one question: *which key pays for
this call?* No HTTP, no parsing, no policy about what the call is for.

Why it exists. The Odds API gives 500 free credits a month on top of a paid
plan, on a separate key. Those free credits cannot be banked: unspent, they
are simply gone at the rollover. So the honest order is **free first, paid
second** — use-it-or-lose-it before use-it-or-keep-it — which makes the paid
allowance last longer at no cost to anything.

Each key is metered SEPARATELY, under its own name, because they are separate
allowances at the provider. Sharing one counter between them would either
refuse calls the free key could still afford or overspend the paid one; a
counter that doesn't match the thing it's protecting is worse than none.

Every key is optional. One key configured behaves exactly like the single-key
source did; no keys at all reports itself unusable rather than pretending.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from data_sources.quota import MonthlyCreditBudget

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class KeyTier:
    """One key, its metering identity, and what it may spend per month.

    ``meter`` becomes the row key in the credit ledger, so it is part of the
    stored contract — renaming one silently resets its counter."""
    meter: str
    key: str
    budget: int


class CreditPool:
    """The provider's keys in SPEND ORDER — earliest entry is spent first."""

    def __init__(self, tiers, memory=None) -> None:
        self._tiers = [t for t in tiers or [] if t and t.key and t.budget > 0]
        self._budgets = {t.meter: MonthlyCreditBudget(t.meter, t.budget,
                                                      memory=memory)
                         for t in self._tiers}

    @property
    def has_key(self) -> bool:
        return bool(self._tiers)

    def select(self, cost: int = 1):
        """The first tier that can still afford ``cost``, or None when every
        allowance is spent. Deterministic: no balancing, no round-robin — the
        order IS the policy."""
        for tier in self._tiers:
            if self._budgets[tier.meter].can_spend(cost):
                return tier
        return None

    def record(self, tier: KeyTier, credits: int, remaining=None) -> None:
        """Charge a call to the tier that paid for it."""
        budget = self._budgets.get(getattr(tier, "meter", None))
        if budget is not None:
            budget.record(credits, remaining)

    # ------------------------------------------------------------- reporting
    def used(self) -> int:
        return sum(b.used() for b in self._budgets.values())

    def budget(self) -> int:
        return sum(t.budget for t in self._tiers)

    def remaining(self) -> int:
        return sum(b.remaining() for b in self._budgets.values())

    def snapshot(self) -> list[dict]:
        """Per-tier state, so a health report can say WHICH allowance is spent
        rather than only that something is."""
        return [{"meter": t.meter,
                 "used": self._budgets[t.meter].used(),
                 "budget": t.budget,
                 "remaining": self._budgets[t.meter].remaining()}
                for t in self._tiers]

    def describe(self) -> str:
        return " · ".join(f"{s['meter']} {s['remaining']}/{s['budget']}"
                          for s in self.snapshot()) or "no keys configured"
