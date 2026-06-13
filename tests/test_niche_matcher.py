"""NicheMarketMatcher: mocked LLM response, confidence filtering, JSON
parsing robustness, and the keyword fallback when the AI is disabled."""

import json

import pytest

from discovery.niche_market_matcher import (
    CHESS_SYSTEM_PROMPT, NicheMarketMatcher, system_prompt_for,
)


class _Block:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Response:
    def __init__(self, text):
        self.content = [_Block(text)]


class FakeClient:
    """Records the prompts it was given and returns a canned JSON payload."""

    def __init__(self, payload_text):
        self.payload_text = payload_text
        self.calls = 0

        class _Messages:
            def __init__(self, outer):
                self.outer = outer

            def create(self, **kwargs):
                self.outer.calls += 1
                self.outer.last_kwargs = kwargs
                return _Response(self.outer.payload_text)

        self.messages = _Messages(self)


def _matcher(config, payload):
    config.ai_enabled = True
    m = NicheMarketMatcher(config)
    m._client = FakeClient(json.dumps(payload))
    return m


MARKETS = [
    {"ticker": "KXCHESSTT-1", "title": "Will Carlsen win Titled Tuesday?"},
    {"ticker": "KXCHESSWCC-1", "title": "FIDE World Championship winner"},
    {"ticker": "KXNBA-1", "title": "Lakers to win the title"},
]


def test_disabled_ai_returns_empty(config):
    config.ai_enabled = False
    m = NicheMarketMatcher(config)
    assert not m.enabled
    assert m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS) == []


def test_confidence_threshold_filters_low_matches(config):
    payload = {"markets": [
        {"ticker": "KXCHESSTT-1", "market_type": "tournament_winner",
         "player_a": "Carlsen", "tournament": "Titled Tuesday",
         "confidence": 0.95},
        {"ticker": "KXCHESSWCC-1", "market_type": "tournament_winner",
         "tournament": "FIDE World Championship", "confidence": 0.5},  # too low
    ]}
    m = _matcher(config, payload)
    claimed = m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS)
    assert [c["ticker"] for c in claimed] == ["KXCHESSTT-1"]


def test_one_batch_call_for_all_markets(config):
    """Single create() call for the whole batch — not one per market."""
    payload = {"markets": [
        {"ticker": "KXCHESSTT-1", "confidence": 0.9},
    ]}
    m = _matcher(config, payload)
    m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS)
    assert m._client.calls == 1


def test_parses_bare_list_payload(config):
    # Model returned a bare JSON list instead of the {"markets": [...]} envelope.
    payload = [{"ticker": "KXCHESSTT-1", "confidence": 0.9}]
    m = _matcher(config, payload)
    assert len(m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS)) == 1


def test_tolerates_markdown_fenced_json(config):
    config.ai_enabled = True
    m = NicheMarketMatcher(config)
    fenced = "```json\n" + json.dumps(
        {"markets": [{"ticker": "KXCHESSTT-1", "confidence": 0.9}]}) + "\n```"
    m._client = FakeClient(fenced)
    assert len(m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS)) == 1


def test_bad_json_degrades_to_empty(config):
    config.ai_enabled = True
    m = NicheMarketMatcher(config)
    m._client = FakeClient("not json at all { oops")
    assert m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS) == []


def test_api_error_degrades_to_empty(config):
    config.ai_enabled = True
    m = NicheMarketMatcher(config)

    class BoomClient:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("api down")

    m._client = BoomClient()
    assert m.match("chess", CHESS_SYSTEM_PROMPT, MARKETS) == []


def test_empty_market_list_skips_llm(config):
    m = _matcher(config, {"markets": []})
    assert m.match("chess", CHESS_SYSTEM_PROMPT, []) == []
    assert m._client.calls == 0


def test_system_prompt_lookup():
    assert system_prompt_for("chess") is CHESS_SYSTEM_PROMPT
    assert system_prompt_for("esports") is not None
    assert system_prompt_for("nonexistent") is None
