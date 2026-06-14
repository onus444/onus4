"""The audit LLM budget is fully separate from the prediction LLM budget:
exhausting one does not affect the other."""

from __future__ import annotations

from engine.llm_budget import LLMBudget


def _prediction_budget(cfg):
    return LLMBudget(cfg)   # defaults read the llm_* keys


def _audit_budget(cfg):
    return LLMBudget(cfg, budget_key="audit_llm_daily_budget_usd",
                     calls_day_key="audit_llm_max_calls_per_day",
                     calls_cycle_key="audit_llm_max_calls_per_cycle",
                     default_budget=5.0, default_calls_day=100,
                     default_calls_cycle=40)


def test_exhausting_audit_budget_leaves_prediction_budget(cfg):
    cfg.llm_daily_budget_usd = 2.0
    cfg.audit_llm_daily_budget_usd = 5.0
    pred = _prediction_budget(cfg)
    audit = _audit_budget(cfg)

    # Burn the entire audit budget.
    audit.record(5.0)
    assert audit.exhausted() is True
    # The prediction budget is untouched.
    assert pred.exhausted() is False
    assert pred.can_spend() is True


def test_exhausting_prediction_budget_leaves_audit_budget(cfg):
    cfg.llm_daily_budget_usd = 2.0
    cfg.audit_llm_daily_budget_usd = 5.0
    pred = _prediction_budget(cfg)
    audit = _audit_budget(cfg)

    pred.record(2.0)
    assert pred.can_spend() is False
    assert audit.exhausted() is False
    assert audit.can_spend() is True


def test_budgets_read_their_own_config_keys(cfg):
    cfg.audit_llm_daily_budget_usd = 9.0
    audit = _audit_budget(cfg)
    assert audit.status()["daily_budget_usd"] == 9.0
    pred = _prediction_budget(cfg)
    assert pred.status()["daily_budget_usd"] == cfg.llm_daily_budget_usd
