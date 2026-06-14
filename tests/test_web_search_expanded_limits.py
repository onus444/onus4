"""Sprint 10 §C: the raised per-purpose web-search budgets are enforced, and the
per-market call recording + cache-hit-rate aggregation are correct."""

import pytest

from audit.web_search import POLICY, WebSearch
from config.global_config import GlobalConfig
from store.market_memory import MarketMemory


@pytest.fixture
def memory():
    mem = MarketMemory(":memory:")
    yield mem
    mem.close()


class _StubSearch(WebSearch):
    """WebSearch with the network replaced by a counter, so rate-limit and cache
    behavior are testable without an API key."""

    def __init__(self, memory, config):
        super().__init__(None, memory, config)
        self.runs = 0

    def _run_search(self, query):
        self.runs += 1
        return [{"title": "r", "url": "u", "snippet": f"snippet for {query}"}]


def _cfg():
    c = GlobalConfig()
    c.web_search_enabled = True
    return c


# ------------------------------------------------------------ raised limits
def test_policy_limits_were_raised():
    assert POLICY["event_registration"]["limit"] == 3
    assert POLICY["roster_change"]["limit"] == 3
    assert POLICY["breaking_news"]["limit"] == 20
    assert POLICY["auditor_verification"]["limit"] == 10
    # TTLs unchanged.
    assert POLICY["event_registration"]["cache_h"] == 24.0
    assert POLICY["roster_change"]["cache_h"] == 6.0
    assert POLICY["breaking_news"]["cache_h"] == 1.0


def test_event_registration_allows_three_then_rate_limits(memory):
    ws = _StubSearch(memory, _cfg())
    ctx = {"market_id": "KX-1"}
    # Distinct queries so each executes (cache wouldn't trigger a rate-limit).
    for i in range(3):
        r = ws.search(f"is player {i} registered", ctx, "event_registration")
        assert not r.get("rate_limited")
        assert r["results"]
    assert ws.runs == 3
    fourth = ws.search("is player 4 registered", ctx, "event_registration")
    assert fourth.get("rate_limited")
    assert ws.runs == 3                       # no fourth network call


def test_separate_markets_have_independent_budgets(memory):
    """event_registration is scoped per market_id — a different market gets its
    own fresh budget."""
    ws = _StubSearch(memory, _cfg())
    for i in range(3):
        ws.search(f"q{i}", {"market_id": "KX-A"}, "event_registration")
    # KX-A exhausted; KX-B still has its full budget.
    r = ws.search("q-other", {"market_id": "KX-B"}, "event_registration")
    assert not r.get("rate_limited")


# ------------------------------------------------ cache-hit-rate aggregation
def test_web_search_activity_cache_hit_rate(memory):
    memory.record_web_search_call("KX-1", "chess", "q1", "breaking_news",
                                  cache_hit=False, snippet="a")
    memory.record_web_search_call("KX-1", "chess", "q1", "breaking_news",
                                  cache_hit=True, snippet="a")
    memory.record_web_search_call("KX-2", "chess", "q2", "event_registration",
                                  cache_hit=True, snippet="b")
    memory.record_web_search_call("KX-2", "chess", "q3", "event_registration",
                                  cache_hit=False, snippet="c")
    act = memory.get_web_search_activity(hours=24)
    assert act["total_calls"] == 4
    assert act["cache_hits"] == 2
    assert act["cache_hit_rate"] == 0.5
    assert act["unique_queries"] == 3         # q1, q2, q3
    assert act["by_purpose"]["breaking_news"]["calls"] == 2
    assert act["by_purpose"]["event_registration"]["cache_hits"] == 1


def test_web_search_calls_for_market(memory):
    memory.record_web_search_call("KX-1", "chess", "q1", "breaking_news",
                                  cache_hit=False, snippet="hit one")
    memory.record_web_search_call("KX-2", "chess", "q2", "breaking_news",
                                  cache_hit=False, snippet="other market")
    calls = memory.get_web_search_calls_for_market("KX-1")
    assert len(calls) == 1
    assert calls[0]["query"] == "q1"
    assert calls[0]["result_snippet"] == "hit one"
    assert calls[0]["cache_hit"] is False
