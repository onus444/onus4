"""AuditorAI: passes correct context, parses record_suggestion tool calls,
writes to the table, and records the cycle in audit_history."""

from __future__ import annotations

from audit.auditor import AuditorAI
from engine.llm_budget import LLMBudget
from tests.audit.conftest import (FakeBlock, FakeClient, FakeResponse,
                                   seed_prediction, tool_use)


def _audit_budget(cfg):
    return LLMBudget(cfg, budget_key="audit_llm_daily_budget_usd",
                     calls_day_key="audit_llm_max_calls_per_day",
                     calls_cycle_key="audit_llm_max_calls_per_cycle",
                     default_budget=5.0, default_calls_day=100,
                     default_calls_cycle=40)


def test_auditor_writes_suggestion_and_records_cycle(mem, led, cfg):
    seed_prediction(mem, led, "AUD-1", niche="chess", quant=0.005,
                    confidence=0.03, subject="Carlsen")
    client = FakeClient([
        FakeResponse([tool_use("record_suggestion", {
            "category": "code", "severity": 4,
            "title": "fix tournament_winner floor",
            "description": "model floors at 0.005",
            "evidence_markets": ["AUD-1"],
            "suggested_action": "look at the model",
            "affected_module": "niches/chess/models/tournament_winner.py"},
            id_="x1")], "tool_use"),
        FakeResponse([FakeBlock("text", text="done")], "end_turn"),
    ])
    auditor = AuditorAI(client, mem, led, web_search=None,
                        llm_budget=_audit_budget(cfg), config=cfg)
    result = auditor.run_audit_cycle(["chess"])

    assert result.new_suggestions == 1
    assert result.audited >= 1
    open_rows = mem.get_open_suggestions()
    assert any(r["title"] == "fix tournament_winner floor" for r in open_rows)

    # The cycle is recorded in audit_history with the right counts.
    hist = mem.get_audit_history()
    assert hist and hist[0]["new_suggestions"] == 1
    assert hist[0]["completed_at"] is not None


def test_auditor_sends_sample_and_system_prompt_in_context(mem, led, cfg):
    seed_prediction(mem, led, "CTX-1", niche="chess", quant=0.7,
                    confidence=0.6, subject="Nakamura")
    client = FakeClient([
        FakeResponse([FakeBlock("text", text="nothing to add")], "end_turn"),
    ])
    auditor = AuditorAI(client, mem, led, web_search=None,
                        llm_budget=_audit_budget(cfg), config=cfg)
    auditor.run_audit_cycle(["chess"])

    assert client.calls, "auditor never called the model"
    call = client.calls[0]
    assert call["system"]   # the auditor system prompt is sent
    user_msg = call["messages"][0]["content"]
    assert "CTX-1" in user_msg          # the sampled market is in the context
    assert "SAMPLE OF" in user_msg


def test_auditor_skips_when_budget_exhausted(mem, led, cfg):
    seed_prediction(mem, led, "B-1", niche="chess", quant=0.005, confidence=0.02)
    cfg.audit_llm_daily_budget_usd = 0.0   # exhausted from the start
    client = FakeClient([])
    auditor = AuditorAI(client, mem, led, web_search=None,
                        llm_budget=_audit_budget(cfg), config=cfg)
    result = auditor.run_audit_cycle(["chess"])
    assert result.skipped is True
    assert client.calls == []              # no LLM call made


def test_auditor_empty_when_nothing_to_audit(mem, led, cfg):
    client = FakeClient([])
    auditor = AuditorAI(client, mem, led, web_search=None,
                        llm_budget=_audit_budget(cfg), config=cfg)
    result = auditor.run_audit_cycle(["chess", "cs2"])
    assert result.empty is True


def test_auditor_records_heuristics_even_if_ai_fails(mem, led, cfg):
    # 12 floored-confidence predictions → H1 heuristic fires deterministically;
    # an AI client that raises should still leave the heuristic suggestion.
    for i in range(12):
        seed_prediction(mem, led, f"HF-{i}", niche="chess", quant=0.5,
                        confidence=0.02, subject=f"P{i}")

    class Boom:
        class messages:
            @staticmethod
            def create(**_):
                raise RuntimeError("api down")

    auditor = AuditorAI(Boom(), mem, led, web_search=None,
                        llm_budget=_audit_budget(cfg), config=cfg)
    result = auditor.run_audit_cycle(["chess"])
    assert result.new_suggestions >= 1
    assert any("floors confidence" in r["title"]
               for r in mem.get_open_suggestions())
