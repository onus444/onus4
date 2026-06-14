"""WebSearch: per-purpose rate limits enforced, cache TTLs honored, disable
flag respected."""

from __future__ import annotations

from audit.web_search import POLICY, WebSearch


class _StubClient:
    """A client whose web_search 'returns' a single canned result each call,
    counting how many times it was actually invoked."""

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


def _ws(mem, cfg, client=None):
    cfg.web_search_enabled = True
    return WebSearch(client or _StubClient(), mem, cfg)


def test_disabled_returns_empty_and_never_calls(mem, cfg):
    cfg.web_search_enabled = False
    client = _StubClient()
    ws = WebSearch(client, mem, cfg)
    out = ws.search("anything", {"niche": "chess"}, "breaking_news")
    assert out["disabled"] is True
    assert out["results"] == []
    assert client.invocations == 0


def test_breaking_news_rate_limit_enforced(mem, cfg):
    client = _StubClient()
    ws = _ws(mem, cfg, client)
    limit = POLICY["breaking_news"]["limit"]   # 5 per niche per day
    # Distinct queries so the cache never short-circuits a call.
    allowed = 0
    for i in range(limit + 3):
        out = ws.search(f"news {i}", {"niche": "chess"}, "breaking_news")
        if out.get("rate_limited"):
            break
        allowed += 1
    assert allowed == limit
    assert client.invocations == limit


def test_event_registration_per_market_limit(mem, cfg):
    client = _StubClient()
    ws = _ws(mem, cfg, client)
    limit = POLICY["event_registration"]["limit"]   # Sprint 10 §C: raised to 3
    allowed = 0
    for i in range(limit + 2):
        out = ws.search(f"is X registered {i}", {"market_id": "M1"},
                        "event_registration")
        if out.get("rate_limited"):
            break
        allowed += 1
    assert allowed == limit
    # A different market is independently allowed (scope = market_id).
    b1 = ws.search("is Y registered", {"market_id": "M2"}, "event_registration")
    assert not b1.get("rate_limited")


def test_cache_hit_avoids_a_second_call(mem, cfg):
    client = _StubClient()
    ws = _ws(mem, cfg, client)
    first = ws.search("roster of T", {"team": "T1"}, "roster_change")
    second = ws.search("roster of T", {"team": "T1"}, "roster_change")
    assert first.get("cached") is False
    assert second.get("cached") is True
    assert client.invocations == 1          # second served from cache


def test_unknown_purpose_errors(mem, cfg):
    ws = _ws(mem, cfg)
    out = ws.search("q", {}, "not_a_purpose")
    assert "error" in out


def test_auditor_verification_three_per_window(mem, cfg):
    client = _StubClient()
    ws = _ws(mem, cfg, client)
    limit = POLICY["auditor_verification"]["limit"]   # 3
    allowed = 0
    for i in range(limit + 2):
        out = ws.search(f"verify {i}", {}, "auditor_verification")
        if out.get("rate_limited"):
            break
        allowed += 1
    assert allowed == limit
