"""LLMBudget: the credit-burn guard. Per-cycle cap, daily call cap, soft
dollar cap with an 80% warning and a 100% halt callback."""

import pytest

from engine.llm_budget import LLMBudget


def test_per_cycle_cap(config):
    config.llm_max_calls_per_scan_cycle = 2
    b = LLMBudget(config)
    b.start_cycle()
    assert b.can_spend()
    b.record(0.0)
    assert b.can_spend()
    b.record(0.0)
    assert not b.can_spend()          # 2 calls used this cycle
    b.start_cycle()                   # new cycle resets the per-cycle counter
    assert b.can_spend()


def test_daily_call_cap(config):
    config.llm_max_calls_per_scan_cycle = 1000
    config.llm_max_calls_per_day = 3
    b = LLMBudget(config)
    b.start_cycle()
    for _ in range(3):
        assert b.can_spend()
        b.record(0.0)
    assert not b.can_spend()


def test_dollar_budget_halts_and_warns(config):
    config.llm_max_calls_per_scan_cycle = 1000
    config.llm_max_calls_per_day = 1000
    config.llm_daily_budget_usd = 1.00
    warns, halts = [], []
    b = LLMBudget(config, on_halt=halts.append, on_warn=warns.append)
    b.start_cycle()
    # Spend up to 0.8 → warn fires once.
    b.record(0.8)
    assert len(warns) == 1
    b.record(0.1)
    assert len(warns) == 1            # not re-warned
    # Now at/over budget → can't spend, halt callback fires once.
    b.record(0.2)                     # total 1.10 ≥ 1.00
    assert not b.can_spend()
    assert not b.can_spend()
    assert len(halts) == 1            # halt notified exactly once


def test_startup_cycle_uses_larger_allowance(config):
    # The one-time startup burst gets its own, larger per-cycle ceiling so an
    # early niche can't exhaust the steady-state cap and starve later niches.
    config.llm_max_calls_per_scan_cycle = 2
    config.llm_startup_budget_calls = 5
    config.llm_max_calls_per_day = 1000
    b = LLMBudget(config)
    b.start_startup_cycle()
    for _ in range(5):
        assert b.can_spend()
        b.record(0.0)
    assert not b.can_spend()              # startup allowance (5) now spent
    # The next steady-state cycle restores the smaller cap and clears override.
    b.start_cycle()
    assert b.can_spend()
    b.record(0.0)
    assert b.can_spend()
    b.record(0.0)
    assert not b.can_spend()              # back to the 2/cycle steady-state cap


def test_startup_cycle_still_respects_daily_dollar_cap(config):
    # The startup allowance only lifts the per-cycle ceiling; the daily call and
    # dollar caps still bind so the burst can't run away with the credit.
    config.llm_startup_budget_calls = 100
    config.llm_max_calls_per_day = 1000
    config.llm_daily_budget_usd = 0.30
    b = LLMBudget(config)
    b.start_startup_cycle()
    b.record(0.30)
    assert not b.can_spend()              # dollar cap halts the burst


def test_status_reports_spend(config):
    config.llm_daily_budget_usd = 2.00
    b = LLMBudget(config)
    b.start_cycle()
    b.record(0.5)
    st = b.status()
    assert st["cost_today_usd"] == pytest.approx(0.5)
    assert st["calls_today"] == 1
    assert st["pct_budget"] == pytest.approx(0.25)
