"""Discord priority queue (Sprint 5 Addendum C/D).

Messages are tiered CRITICAL/HIGH/NORMAL/LOW. Under saturation the LOWEST
priority is shed first, a CRITICAL bumps a LOW rather than the reverse, and the
burst warning fires at most once per minute.
"""

import logging

import pytest

from reporting.discord_reporter import (
    MessagePriority, _PRIORITY_CAPS, _WebhookClient,
)


def _client(**kw):
    kw.setdefault("autostart", False)
    kw.setdefault("block_timeout", 0.0)
    return _WebhookClient("u", **kw)


def test_drains_in_priority_order():
    client = _client()
    client.enqueue({"id": "low"}, priority=MessagePriority.LOW)
    client.enqueue({"id": "normal"}, priority=MessagePriority.NORMAL)
    client.enqueue({"id": "crit"}, priority=MessagePriority.CRITICAL)
    client.enqueue({"id": "high"}, priority=MessagePriority.HIGH)
    ids = [p["id"] for p in client._queue]
    assert ids == ["crit", "high", "normal", "low"]


def test_critical_bumps_low_low_dropped_first():
    client = _client(max_queue=3)
    client.enqueue({"id": "low1"}, priority=MessagePriority.LOW)
    client.enqueue({"id": "normal1"}, priority=MessagePriority.NORMAL)
    client.enqueue({"id": "high1"}, priority=MessagePriority.HIGH)
    # Saturated (3/3). A CRITICAL must bump the LOWEST-priority message (low1).
    client.enqueue({"id": "crit1"}, critical=True)
    ids = [p["id"] for p in client._queue]
    assert "crit1" in ids
    assert "low1" not in ids                 # LOW shed first
    assert "normal1" in ids and "high1" in ids


def test_normal_cannot_bump_higher_priority():
    client = _client(max_queue=2)
    client.enqueue({"id": "crit1"}, critical=True)
    client.enqueue({"id": "high1"}, priority=MessagePriority.HIGH)
    # Saturated with more-important messages; a NORMAL has nothing to bump and
    # is dropped rather than evicting a CRITICAL/HIGH.
    client.enqueue({"id": "normal1"}, priority=MessagePriority.NORMAL)
    ids = [p["id"] for p in client._queue]
    assert ids == ["crit1", "high1"]


def test_critical_never_dropped_exceeds_bound():
    client = _client(max_queue=2)
    for i in range(5):
        client.enqueue({"id": f"crit{i}"}, critical=True)
    assert len(client._queue) == 5           # bound exceeded, none dropped


def test_burst_warning_fires_at_most_once_per_minute(caplog):
    client = _client(max_queue=1)
    client.enqueue({"id": "keep"}, priority=MessagePriority.NORMAL)
    with caplog.at_level(logging.WARNING, logger="reporting.discord_reporter"):
        for i in range(50):                  # 50 drops in a tight burst
            client.enqueue({"id": f"d{i}"}, priority=MessagePriority.LOW)
    warnings = [r for r in caplog.records if "dropped" in r.getMessage()]
    assert len(warnings) == 1


def test_priority_caps_match_spec():
    assert _PRIORITY_CAPS[MessagePriority.CRITICAL] == 200
    assert _PRIORITY_CAPS[MessagePriority.HIGH] == 100
    assert _PRIORITY_CAPS[MessagePriority.NORMAL] == 50
    assert _PRIORITY_CAPS[MessagePriority.LOW] == 20
