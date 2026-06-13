"""Per-niche prompt specialization (Sprint 5 Addendum A).

Each niche exposes its own ``researcher_system_prompt`` and ``scope_definition``,
and the AI orchestrator addresses the LLM with the ACTIVE niche's prompt (CS2 vs
chess are not interchangeable). The series matcher uses the niche's scope.
"""

import pytest

from engine.ai_orchestrator import AIOrchestrator, _SYSTEM_PROMPT
from niches.chess.niche import ChessNiche
from niches.cs2.niche import Cs2Niche


@pytest.fixture
def niches(config):
    return {"chess": ChessNiche(config), "cs2": Cs2Niche(config)}


def test_each_niche_exposes_prompts(niches):
    chess, cs2 = niches["chess"], niches["cs2"]
    assert "chess analyst" in chess.researcher_system_prompt.lower()
    assert "counter-strike 2" in cs2.researcher_system_prompt.lower()
    # Scope statements encode what's in/out of scope.
    assert "chess" in chess.scope_definition.lower()
    assert "cs2" in cs2.scope_definition.lower() or \
        "counter-strike" in cs2.scope_definition.lower()
    # CS2 v1 scope explicitly excludes the other games.
    assert "valorant" in cs2.scope_definition.lower()


def test_prompts_are_distinct(niches):
    assert (niches["chess"].researcher_system_prompt
            != niches["cs2"].researcher_system_prompt)


def test_chess_prompt_mentions_chess_features(niches):
    p = niches["chess"].researcher_system_prompt.lower()
    assert "glicko" in p or "rating deviation" in p
    assert "time control" in p


def test_cs2_prompt_mentions_cs2_features(niches):
    p = niches["cs2"].researcher_system_prompt.lower()
    assert "map" in p          # map veto / per-map win rates
    assert "lan" in p          # online vs LAN
    assert "roster" in p or "stand-in" in p


def test_orchestrator_uses_active_niche_prompt(niches):
    # Sprint 7 §7: every researcher prompt is the niche's domain-expert prompt
    # WITH the self-awareness preamble prepended.
    orch = AIOrchestrator(None)
    chess = orch._system_prompt_for(niches["chess"])
    assert niches["chess"].researcher_system_prompt in chess
    assert "one component of onus4" in chess        # the preamble is present
    assert chess.endswith(niches["chess"].researcher_system_prompt)
    cs2 = orch._system_prompt_for(niches["cs2"])
    assert niches["cs2"].researcher_system_prompt in cs2
    assert "one component of onus4" in cs2


def test_orchestrator_falls_back_to_generic_without_niche():
    orch = AIOrchestrator(None)
    prompt = orch._system_prompt_for(None)
    assert prompt.endswith(_SYSTEM_PROMPT)          # generic prompt at the core
    assert "one component of onus4" in prompt       # with the preamble
