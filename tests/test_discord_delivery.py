"""Webhook delivery robustness: a 429 is retried (never silently dropped), and a
minimum inter-send gap paces the daemon drain so a full marketing thread doesn't
trip Discord's short-term burst limit."""

import time

import pytest

import reporting.discord_reporter as dr
from reporting.discord_reporter import _WebhookClient


class _Resp:
    def __init__(self, status, retry_after=None):
        self.status_code = status
        self._retry_after = retry_after
        self.headers = {}

    def json(self):
        return {"retry_after": self._retry_after} if self._retry_after else {}


def _client(**kw):
    kw.setdefault("autostart", False)
    return _WebhookClient("u", **kw)


def test_429_is_retried_then_succeeds_not_dropped(monkeypatch):
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append(json)
        # First two attempts are throttled, third succeeds.
        return _Resp(429, retry_after=0.001) if len(calls) < 3 else _Resp(204)

    monkeypatch.setattr(dr.requests, "post", fake_post)
    client = _client(max_retries_429=4, max_retry_sleep=0.01)
    client._post({"content": "hi"})
    assert len(calls) == 3                    # retried through the 429s, delivered
    assert len(client._sent_at) == 1          # recorded exactly one completed send


def test_429_gives_up_after_bound_without_hanging(monkeypatch):
    calls = []

    def always_429(url, json=None, timeout=None):
        calls.append(json)
        return _Resp(429, retry_after=0.001)

    monkeypatch.setattr(dr.requests, "post", always_429)
    client = _client(max_retries_429=2, max_retry_sleep=0.01)
    client._post({"content": "hi"})
    assert len(calls) == 3                     # initial + 2 retries, then gives up


def test_retry_after_prefers_json_then_header():
    assert _WebhookClient._retry_after_seconds(_Resp(429, retry_after=2.5)) == 2.5
    r = _Resp(429)
    r.headers = {"Retry-After": "4"}
    assert _WebhookClient._retry_after_seconds(r) == 4.0


def test_min_send_gap_paces_but_only_after_a_send():
    client = _client(min_send_interval=0.5)
    # Nothing sent yet → no gap wait (the first message goes immediately).
    with client._cv:
        assert client._gap_wait_locked() == 0.0
        client._sent_at.append(time.monotonic())
        # Immediately after a send, the next must wait ~the gap.
        assert client._gap_wait_locked() > 0.3


def test_pacing_off_by_default_keeps_flush_deterministic():
    # Default min_send_interval=0 → gap wait is always 0, so drain_pending empties
    # the queue in one shot (the property tests rely on).
    client = _client()
    with client._cv:
        client._sent_at.append(time.monotonic())
        assert client._gap_wait_locked() == 0.0
