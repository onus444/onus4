"""Sprint 16: the shared LLMClient wrapper.

Owns model resolution by role and prompt-cache injection (system + last tool),
and returns the resolved model so callers can record tier-appropriate cost.
"""

import pytest

from engine.llm_client import LLMClient


class _FakeInner:
    """Captures the kwargs of the last messages.create call."""

    def __init__(self):
        self.last = None
        self.messages = self

    def create(self, **kwargs):
        self.last = kwargs
        return "RESPONSE"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for knob in ("ONUS4_MODEL_FAST", "ONUS4_MODEL_BALANCED", "ONUS4_MODEL_DEEP",
                 "ONUS4_MODEL_RESEARCH", "ONUS4_MODEL_DISCOVERY"):
        monkeypatch.delenv(knob, raising=False)


def _client(config):
    inner = _FakeInner()
    return LLMClient(config, client=inner), inner


def test_returns_response_and_resolved_model(config):
    config.ai_model = "claude-opus-4-8"
    llm, _ = _client(config)
    resp, model = llm.create("research", messages=[{"role": "user",
                                                    "content": "hi"}],
                             max_tokens=10)
    assert resp == "RESPONSE"
    assert model == "claude-sonnet-4-6"   # research -> balanced


def test_model_passed_to_api(config):
    config.ai_model = "claude-opus-4-8"
    llm, inner = _client(config)
    llm.create("discovery", messages=[{"role": "user", "content": "x"}],
               max_tokens=10)
    assert inner.last["model"] == "claude-haiku-4-5-20251001"  # discovery -> fast


def test_cache_injected_on_system_and_last_tool(config):
    llm, inner = _client(config)
    tools = [{"name": "a", "input_schema": {}},
             {"name": "b", "input_schema": {}}]
    llm.create("research", system="SYSTEM PROMPT", tools=tools,
               messages=[{"role": "user", "content": "x"}], max_tokens=10)
    sys_blocks = inner.last["system"]
    assert isinstance(sys_blocks, list)
    assert sys_blocks[0]["text"] == "SYSTEM PROMPT"
    assert sys_blocks[0]["cache_control"] == {"type": "ephemeral"}
    sent_tools = inner.last["tools"]
    # Only the LAST tool carries the cache breakpoint.
    assert "cache_control" not in sent_tools[0]
    assert sent_tools[-1]["cache_control"] == {"type": "ephemeral"}


def test_cache_does_not_mutate_caller_tools(config):
    llm, _ = _client(config)
    tools = [{"name": "a", "input_schema": {}}]
    llm.create("research", tools=tools,
               messages=[{"role": "user", "content": "x"}], max_tokens=10)
    # The caller's list/dict must be untouched (deep-copied inside).
    assert "cache_control" not in tools[0]


def test_cache_false_leaves_system_and_tools_raw(config):
    llm, inner = _client(config)
    tools = [{"name": "a", "input_schema": {}}]
    llm.create("credit_probe", system="S", tools=tools,
               messages=[{"role": "user", "content": "x"}], max_tokens=1,
               cache=False)
    assert inner.last["system"] == "S"
    assert "cache_control" not in inner.last["tools"][0]


def test_tool_choice_passthrough(config):
    llm, inner = _client(config)
    choice = {"type": "tool", "name": "record_decision"}
    llm.create("decision", tools=[{"name": "record_decision",
                                   "input_schema": {}}],
               tool_choice=choice,
               messages=[{"role": "user", "content": "x"}], max_tokens=10)
    assert inner.last["tool_choice"] == choice


def test_no_system_key_when_absent(config):
    llm, inner = _client(config)
    llm.create("research", messages=[{"role": "user", "content": "x"}],
               max_tokens=10)
    assert "system" not in inner.last
    assert "tools" not in inner.last


def test_cost_for_role(config):
    llm, _ = _client(config)
    assert llm.cost_for("research") == 0.04   # balanced
    assert llm.cost_for("discovery") == 0.005  # fast
