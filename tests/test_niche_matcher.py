"""NicheMarketMatcher.classify_series: tool_use structured output, confidence
threshold handed back to the caller, one-batch-per-niche, and graceful
degradation when the LLM is disabled or errors.

The matcher now returns RAW classifications (is_match + confidence); the
DiscoveryCoordinator applies the confidence threshold and caches verdicts.
"""

import pytest

from discovery.niche_market_matcher import (
    CLASSIFY_SERIES_TOOL, NicheMarketMatcher, system_prompt_for,
)


class _ToolUseBlock:
    def __init__(self, payload):
        self.type = "tool_use"
        self.name = "classify_series"
        self.input = payload


class _TextBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Response:
    def __init__(self, content):
        self.content = content
        self.stop_reason = "tool_use"


class FakeClient:
    """Returns the canned tool_use payload and records the call kwargs."""

    def __init__(self, content):
        self._content = content
        self.calls = 0
        self.last_kwargs = None

        class _Messages:
            def __init__(self, outer):
                self.outer = outer

            def create(self, **kwargs):
                self.outer.calls += 1
                self.outer.last_kwargs = kwargs
                return _Response(self.outer._content)

        self.messages = _Messages(self)


SERIES = [
    {"series_ticker": "KXCHESSTT", "title": "Titled Tuesday", "category": "Chess"},
    {"series_ticker": "KXCHESSWCC", "title": "World Chess Championship",
     "category": ""},
    {"series_ticker": "KXNBA", "title": "NBA Championship", "category": "Sports"},
]


def _matcher(config, content):
    config.ai_enabled = True
    m = NicheMarketMatcher(config)
    m._client = FakeClient(content)
    return m


def test_disabled_ai_returns_empty(config):
    config.ai_enabled = False
    m = NicheMarketMatcher(config)
    assert not m.enabled
    assert m.classify_series("chess", SERIES) == []


def test_tool_use_payload_parsed(config):
    payload = {"classifications": [
        {"series_ticker": "KXCHESSTT", "is_match": True, "confidence": 0.95,
         "reasoning": "Titled Tuesday is a chess tournament."},
        {"series_ticker": "KXNBA", "is_match": False, "confidence": 0.99,
         "reasoning": "NBA is basketball."},
    ]}
    m = _matcher(config, [_ToolUseBlock(payload)])
    out = m.classify_series("chess", SERIES)
    assert {c["series_ticker"] for c in out} == {"KXCHESSTT", "KXNBA"}
    by = {c["series_ticker"]: c for c in out}
    assert by["KXCHESSTT"]["is_match"] is True
    assert by["KXNBA"]["is_match"] is False


def test_forces_tool_choice(config):
    """The call must pin tool_choice to classify_series — no prose JSON."""
    m = _matcher(config, [_ToolUseBlock({"classifications": []})])
    m.classify_series("chess", SERIES)
    kw = m._client.last_kwargs
    assert kw["tool_choice"] == {"type": "tool", "name": "classify_series"}
    # The wrapper may tag the last tool with a cache_control breakpoint; the
    # tool itself is still the single classify_series schema.
    assert len(kw["tools"]) == 1
    assert kw["tools"][0]["name"] == "classify_series"


def test_one_batch_call_for_all_series(config):
    m = _matcher(config, [_ToolUseBlock({"classifications": [
        {"series_ticker": "KXCHESSTT", "is_match": True, "confidence": 0.9,
         "reasoning": "x"}]})])
    m.classify_series("chess", SERIES)
    assert m._client.calls == 1


def test_prose_preamble_is_ignored(config):
    """A stray text block before the tool_use must not break parsing."""
    content = [
        _TextBlock("Looking through this list, all the markets contain..."),
        _ToolUseBlock({"classifications": [
            {"series_ticker": "KXCHESSTT", "is_match": True, "confidence": 0.9,
             "reasoning": "x"}]}),
    ]
    m = _matcher(config, content)
    out = m.classify_series("chess", SERIES)
    assert len(out) == 1


def test_no_tool_call_degrades_to_empty(config):
    m = _matcher(config, [_TextBlock("I refuse to use the tool")])
    assert m.classify_series("chess", SERIES) == []


def test_api_error_degrades_to_empty(config):
    config.ai_enabled = True
    m = NicheMarketMatcher(config)

    class BoomClient:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("api down")

    m._client = BoomClient()
    assert m.classify_series("chess", SERIES) == []


def test_empty_series_list_skips_llm(config):
    m = _matcher(config, [_ToolUseBlock({"classifications": []})])
    assert m.classify_series("chess", []) == []
    assert m._client.calls == 0


def test_budget_exhaustion_skips_llm(config):
    class SpentBudget:
        def can_spend(self):
            return False

        def record(self, cost):
            pass

    m = _matcher(config, [_ToolUseBlock({"classifications": []})])
    assert m.classify_series("chess", SERIES, budget=SpentBudget()) == []
    assert m._client.calls == 0


def test_budget_recorded_per_batch(config):
    class CountingBudget:
        def __init__(self):
            self.records = 0

        def can_spend(self):
            return True

        def record(self, cost):
            self.records += 1

    budget = CountingBudget()
    m = _matcher(config, [_ToolUseBlock({"classifications": [
        {"series_ticker": "KXCHESSTT", "is_match": True, "confidence": 0.9,
         "reasoning": "x"}]})])
    m.classify_series("chess", SERIES, budget=budget)
    assert budget.records == 1


def test_system_prompt_lookup():
    assert system_prompt_for("chess") is not None
    assert system_prompt_for("cs2") is not None
    assert system_prompt_for("nonexistent") is None
