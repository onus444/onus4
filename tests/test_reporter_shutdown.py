"""Discord reporter graceful shutdown.

Each webhook has a daemon drain thread. A daemon thread dies with the process
— UNLESS the process never actually exits (e.g. an unhandled error in the
scheduler that doesn't propagate out of run_forever). That's how two 'stopped'
bots kept posting to Discord for hours. An explicit shutdown signals every
worker to stop and joins it, so no thread outlives the intended exit.
"""

import threading

import pytest

import reporting.discord_reporter as dr
from reporting.discord_reporter import DiscordReporter

SYSTEM_URL = "https://discord.test/system"
CHESS_URL = "https://discord.test/chess"


class _FakeResponse:
    status_code = 204


@pytest.fixture
def posts(monkeypatch):
    sent = []

    def fake_post(url, json=None, timeout=None):
        sent.append((url, json))
        return _FakeResponse()

    monkeypatch.setattr(dr.requests, "post", fake_post)
    return sent


@pytest.fixture
def reporter(config, posts):
    config.discord_enabled = True
    config.discord_system_webhook = SYSTEM_URL
    config.discord_niche_webhooks = {"chess": CHESS_URL}
    return DiscordReporter(config)        # real daemon drain threads


def _spawn_clients(reporter):
    """Force two webhook clients (system + chess) to exist with live threads."""
    reporter.send_to_system({"title": "hi"})
    reporter.send_to_niche("chess", {"title": "hi"})
    return list(reporter._clients.values())


def test_shutdown_sets_stop_event_on_all_clients(reporter):
    clients = _spawn_clients(reporter)
    assert clients                                   # sanity: clients created
    assert all(not c.stop_event.is_set() for c in clients)
    reporter.shutdown(timeout=5)
    assert all(c.stop_event.is_set() for c in clients)


def test_shutdown_joins_all_workers(reporter):
    clients = _spawn_clients(reporter)
    workers = [c._thread for c in clients]
    assert all(w.is_alive() for w in workers)        # running before shutdown
    reporter.shutdown(timeout=5)
    assert all(not w.is_alive() for w in workers)     # exited within timeout


def test_shutdown_is_idempotent(reporter):
    _spawn_clients(reporter)
    reporter.shutdown(timeout=5)
    reporter.shutdown(timeout=5)                      # second call is a no-op
    assert reporter._shutdown_called is True


def test_shutdown_with_no_clients_is_safe(reporter):
    # No messages sent → no clients spawned yet. Must not raise.
    reporter.shutdown(timeout=1)


def test_no_lingering_threads_for_this_reporter(reporter):
    clients = _spawn_clients(reporter)
    our_threads = {c._thread for c in clients}
    reporter.shutdown(timeout=5)
    lingering = [t for t in threading.enumerate()
                 if t in our_threads and t.is_alive()]
    assert lingering == []
