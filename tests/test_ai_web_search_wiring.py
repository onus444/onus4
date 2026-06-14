"""The per-prediction AI's web_search tool is wired to the shared WebSearch.

These tests pin the Sprint-10 wiring: the AI orchestrator delegates web search
to the ONE ``audit.web_search.WebSearch`` instance (so rate limits + cache are
centralized and shared with the auditor), degrades to the legacy "not
configured" stub when no WebSearch is injected, and never lets a search failure
crash the AI call.
"""

from __future__ import annotations

import pytest

from audit.web_search import WebSearch
from config.global_config import GlobalConfig
from engine.ai_orchestrator import AIOrchestrator
from store.market_memory import MarketMemory

_NOT_CONFIGURED = "web search not configured in this deployment"


class _StubClient:
    """Anthropic client whose web_search 'returns' a single canned summary each
    call, counting how many times it was actually invoked (network hits)."""

    def __init__(self):
        self.invocations = 0
        self.messages = self

    def create(self, **_):
        self.invocations += 1

        class _Block:
            type = "text"
            text = "a fresh fact"

        class _Resp:
            content = [_Block()]

        return _Resp()


@pytest.fixture
def mem(tmp_path):
    m = MarketMemory(str(tmp_path / "mem.sqlite"))
    yield m
    m.close()


@pytest.fixture
def cfg(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    c = GlobalConfig()
    c.ai_enabled = False
    c.web_search_enabled = True
    return c


def test_injected_web_search_dispatches_through(mem, cfg):
    """With a WebSearch injected, the AI's tool dispatches through it and gets
    real result shape — NOT the "not configured" stub."""
    client = _StubClient()
    ws = WebSearch(client, mem, cfg)
    ai = AIOrchestrator(cfg, memory=mem, web_search=ws)
    assert ai.web_search_fn is not None

    out = ai._execute_web_search("chess", "Carlsen", "Carlsen withdrawal",
                                 purpose="breaking_news", market_id="M1")
    assert out.get("note") != _NOT_CONFIGURED
    assert out["results"]                 # the stub yields a summary result
    assert out.get("purpose") == "breaking_news"
    assert client.invocations == 1


def test_no_web_search_returns_not_configured_stub(cfg):
    """With no WebSearch (legacy/unwired), behavior is unchanged: the stub."""
    ai = AIOrchestrator(cfg)
    assert ai.web_search_fn is None
    out = ai._execute_web_search("chess", "Carlsen", "anything",
                                 purpose="breaking_news")
    assert out["results"] == []
    assert out["note"] == _NOT_CONFIGURED


def test_cache_shared_between_ai_and_auditor(mem, cfg):
    """One cache entry serves both consumers: an AI-driven search and a later
    auditor-style call on the SAME instance with matching purpose/scope/query
    hits the cache — only one network hit total."""
    client = _StubClient()
    ws = WebSearch(client, mem, cfg)
    ai = AIOrchestrator(cfg, memory=mem, web_search=ws)

    first = ai._execute_web_search("chess", "Carlsen", "shared query",
                                   purpose="breaking_news", market_id="M1")
    assert first.get("cached") is False
    assert client.invocations == 1

    # A second consumer (the auditor uses the same shared WebSearch) querying the
    # same purpose+scope+query is served from the one cache entry.
    second = ws.search("shared query", {"niche": "chess"}, "breaking_news")
    assert second.get("cached") is True
    assert client.invocations == 1        # no second network hit


def test_two_ai_calls_within_ttl_one_network_hit(mem, cfg):
    """Two consecutive AI searches for the same thing produce one network hit —
    the cache lives in the shared WebSearch, not duplicated in the AI layer."""
    client = _StubClient()
    ws = WebSearch(client, mem, cfg)
    ai = AIOrchestrator(cfg, memory=mem, web_search=ws)

    ai._execute_web_search("cs2", "WRAITH", "same q",
                           purpose="breaking_news", market_id="M1")
    ai._execute_web_search("cs2", "WRAITH", "same q",
                           purpose="breaking_news", market_id="M1")
    assert client.invocations == 1


def test_dispatcher_catches_exceptions(mem, cfg):
    """A failed search degrades to empty results — it must not crash the AI."""

    class _BoomWebSearch:
        def search(self, **_):
            raise RuntimeError("boom")

    ai = AIOrchestrator(cfg, memory=mem, web_search=_BoomWebSearch())
    out = ai._dispatch_web_search(
        "q", {"niche": "chess", "purpose": "breaking_news"})
    assert out["results"] == []
    assert "boom" in out["error"]


def test_disabled_flag_degrades_cleanly(mem, cfg):
    """If web_search_enabled is off, the wrapper returns a disabled result and
    the AI tolerates it (no crash, empty results)."""
    cfg.web_search_enabled = False
    ws = WebSearch(_StubClient(), mem, cfg)
    ai = AIOrchestrator(cfg, memory=mem, web_search=ws)
    out = ai._execute_web_search("chess", "Carlsen", "q",
                                 purpose="breaking_news", market_id="M1")
    assert out["results"] == []
    assert out.get("disabled") is True
