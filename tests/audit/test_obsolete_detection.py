"""Marking a suggestion obsolete preserves the row with status='obsolete' and an
obsoleted_reason — the auditor noticing a fix lands cleanly."""

from __future__ import annotations

from audit.auditor import AuditorAI
from audit.suggestion import Suggestion
from engine.llm_budget import LLMBudget
from tests.audit.conftest import FakeBlock, FakeClient, FakeResponse, \
    seed_prediction, tool_use


def _budget(cfg):
    return LLMBudget(cfg, budget_key="audit_llm_daily_budget_usd",
                     calls_day_key="audit_llm_max_calls_per_day",
                     calls_cycle_key="audit_llm_max_calls_per_cycle",
                     default_budget=5.0)


def test_mark_obsolete_preserves_row(mem):
    s = Suggestion.create("code", 4, "old PlayerResolver bug", "desc",
                          affected_module="niches/chess/player_resolver.py")
    s.first_seen_at = s.last_seen_at = "2026-06-01T00:00:00Z"
    mem.upsert_suggestion(s)

    mem.mark_suggestion_status(s.suggestion_id, "obsolete",
                               note="symptom gone in recent predictions")
    row = mem.get_suggestion(s.suggestion_id)
    assert row is not None                       # row preserved, not deleted
    assert row["status"] == "obsolete"
    assert row["obsoleted_reason"] == "symptom gone in recent predictions"
    assert row["obsoleted_at"]
    # And it leaves the open queue.
    assert all(r["suggestion_id"] != s.suggestion_id
               for r in mem.get_open_suggestions())


def test_auditor_marks_existing_obsolete(mem, led, cfg):
    seed_prediction(mem, led, "OB-1", niche="chess", quant=0.5, confidence=0.4,
                    subject="Carlsen", settled=True)
    existing = Suggestion.create("code", 4, "stale handle bug", "d",
                                 affected_module="x.py")
    existing.first_seen_at = existing.last_seen_at = "2026-06-01T00:00:00Z"
    mem.upsert_suggestion(existing)

    client = FakeClient([
        FakeResponse([tool_use("mark_suggestion_obsolete", {
            "suggestion_id": existing.suggestion_id,
            "reason": "no longer seen"}, id_="o1")], "tool_use"),
        FakeResponse([FakeBlock("text", text="done")], "end_turn"),
    ])
    auditor = AuditorAI(client, mem, led, web_search=None,
                        llm_budget=_budget(cfg), config=cfg)
    result = auditor.run_audit_cycle(["chess"])
    assert result.obsoleted == 1
    assert mem.get_suggestion(existing.suggestion_id)["status"] == "obsolete"
