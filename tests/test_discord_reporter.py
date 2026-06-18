"""Discord reporter: per-niche routing, rate limiting, queue overflow policy,
and the never-break-trading posture."""

import pytest

import reporting.discord_reporter as dr
from reporting.discord_reporter import DiscordReporter, _WebhookClient

SYSTEM_URL = "https://discord.test/system"
CHESS_URL = "https://discord.test/chess"


class _FakeResponse:
    status_code = 204


@pytest.fixture
def posts(monkeypatch):
    """Capture every webhook POST as (url, payload)."""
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
    rep = DiscordReporter(config)
    rep._autostart = False      # tests drain deterministically
    return rep


def _drain_all(reporter):
    for client in reporter._clients.values():
        client.drain_pending()


# --------------------------------------------------------------- routing
def test_niche_event_routes_to_niche_webhook(reporter, posts, config):
    config.report_scan_summary = True
    reporter.niche_scan_complete("chess", {"markets": 3, "predictions": 1,
                                           "orders": 0, "rejections": {}})
    _drain_all(reporter)
    assert len(posts) == 1
    assert posts[0][0] == CHESS_URL


def test_system_event_routes_to_system_webhook(reporter, posts):
    reporter.pulse({"mode": "PAPER", "venue": "paper", "cash": 1000,
                    "exposure": 0, "guardian": {}})
    _drain_all(reporter)
    assert posts[0][0] == SYSTEM_URL


def test_unconfigured_niche_falls_back_to_system_with_label(reporter, posts, config):
    config.report_scan_summary = True
    reporter.niche_scan_complete("cs2", {"markets": 1, "rejections": {}})
    _drain_all(reporter)
    assert posts[0][0] == SYSTEM_URL
    title = posts[0][1]["embeds"][0]["title"]
    assert title.startswith("[cs2]")


def test_disabled_reporter_sends_nothing(config, posts):
    config.discord_enabled = False
    rep = DiscordReporter(config)
    rep.pulse({"guardian": {}})
    rep.guardian_event("kill_switch", {})
    assert posts == []


# ----------------------------------------------------------- queue policy
def test_overflow_drops_lowest_priority_never_a_bet(posts):
    # Sprint 5: under saturation the LOWEST-priority message is shed; a CRITICAL
    # bet bumps a NORMAL message rather than the reverse.
    client = _WebhookClient("u", max_queue=3, autostart=False)
    client.enqueue({"id": "pulse1"}, critical=False)     # NORMAL
    client.enqueue({"id": "bet1"}, critical=True)        # CRITICAL
    client.enqueue({"id": "pulse2"}, critical=False)     # NORMAL
    client.enqueue({"id": "bet2"}, critical=True)        # drops pulse1 (NORMAL)
    client.enqueue({"id": "settlement"}, critical=True)  # drops pulse2 (NORMAL)
    # Drain order is priority-first: the three criticals, no pulses left.
    ids = [p["id"] for p in client._queue]
    assert ids == ["bet1", "bet2", "settlement"]


def test_critical_bumps_low_under_saturation(posts):
    from reporting.discord_reporter import MessagePriority
    client = _WebhookClient("u", max_queue=2, autostart=False, block_timeout=0.0)
    client.enqueue({"id": "low1"}, priority=MessagePriority.LOW)
    client.enqueue({"id": "low2"}, priority=MessagePriority.LOW)
    # Queue is saturated with LOW; a CRITICAL must bump the oldest LOW.
    client.enqueue({"id": "bet1"}, critical=True)
    ids = [p["id"] for p in client._queue]
    assert "bet1" in ids
    assert "low1" not in ids            # the LOW was dropped first
    assert ids[0] == "bet1"             # critical drains first


def test_overflow_with_only_critical_keeps_all(posts):
    # No less-important message to shed: a CRITICAL is never dropped, the bound
    # is exceeded instead (block_timeout=0 keeps the test instant).
    client = _WebhookClient("u", max_queue=2, autostart=False, block_timeout=0.0)
    for i in range(4):
        client.enqueue({"id": f"bet{i}"}, critical=True)
    assert len(client._queue) == 4


def test_burst_warning_throttled_to_once_per_minute(posts, caplog):
    import logging
    from reporting.discord_reporter import MessagePriority
    client = _WebhookClient("u", max_queue=2, autostart=False, block_timeout=0.0)
    client.enqueue({"id": "n1"}, priority=MessagePriority.NORMAL)
    client.enqueue({"id": "n2"}, priority=MessagePriority.NORMAL)
    with caplog.at_level(logging.WARNING, logger="reporting.discord_reporter"):
        for i in range(20):            # a burst of dropped NORMAL messages
            client.enqueue({"id": f"drop{i}"}, priority=MessagePriority.NORMAL)
    drops = [r for r in caplog.records if "dropped" in r.getMessage()]
    assert len(drops) == 1             # at most one warning per minute


# ----------------------------------------------------------- rate limiting
def test_rate_limiter_caps_sends_per_window(posts):
    client = _WebhookClient("u", max_queue=50, rate_limit=2,
                            window_seconds=60.0, autostart=False)
    for i in range(3):
        client.enqueue({"id": i})
    assert client.drain_pending() == 2          # window full after 2
    assert len(posts) == 2
    assert len(client._queue) == 1              # third queued, not dropped
    assert client._seconds_until_slot() > 0


def test_window_expiry_frees_slots(posts):
    client = _WebhookClient("u", rate_limit=2, window_seconds=60.0,
                            autostart=False)
    client._sent_at = [0.0, 0.0]                # ancient sends
    assert client._seconds_until_slot() == 0.0  # expired entries pruned


# ------------------------------------------------------------- guardian
def test_guardian_event_bypasses_queue(reporter, posts):
    reporter.guardian_event("circuit_breaker_trip", {"reason": "daily_loss"})
    # No drain: must have posted synchronously, straight to system channel.
    assert len(posts) == 1
    assert posts[0][0] == SYSTEM_URL
    embed = posts[0][1]["embeds"][0]
    assert "circuit_breaker_trip" in embed["title"]
    assert embed["color"] == dr.BAD


def test_send_failure_never_raises(reporter, monkeypatch):
    def boom(*a, **k):
        raise OSError("discord down")

    monkeypatch.setattr(dr.requests, "post", boom)
    reporter.guardian_event("kill_switch", {})          # synchronous path
    client = reporter._clients[SYSTEM_URL]
    client.enqueue({"x": 1})
    client.drain_pending()                              # queued path


# ---------------------------------------------------------------- embeds
def test_embed_footer_has_niche_and_central_time(reporter, posts, config):
    config.report_scan_summary = True
    # Sprint 6: footers display Central time (Dallas), not UTC.
    reporter.niche_scan_complete("chess", {"rejections": {}})
    _drain_all(reporter)
    footer = posts[0][1]["embeds"][0]["footer"]["text"]
    assert footer.startswith("onus4 • chess • ")
    assert footer.endswith("CDT") or footer.endswith("CST")


def test_scan_summary_shows_top_pass_reason(reporter, posts, config):
    config.report_scan_summary = True
    reporter.niche_scan_complete("chess", {
        "markets": 5, "predictions": 4, "orders": 1,
        "rejections": {"edge_below_cushion": 2, "spread_too_wide": 1},
    })
    _drain_all(reporter)
    fields = {f["name"]: f["value"] for f in posts[0][1]["embeds"][0]["fields"]}
    assert fields["Passes"] == "3 (top: edge_below_cushion)"


def test_ai_human_action_goes_to_system_channel(reporter, posts):
    reporter.ai_human_action_required(
        "chess", "MKT-1", "FIDE live ratings API requires registration")
    _drain_all(reporter)
    assert posts[0][0] == SYSTEM_URL    # never the niche channel
    embed = posts[0][1]["embeds"][0]
    assert "Human Action Required" in embed["title"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert fields["Niche"] == "chess"
    assert "registration" in fields["What to do"]


def test_data_wishlist_goes_to_system_and_dedups(reporter, posts):
    reporter.EMIT_DATA_WISHLIST = True          # opt back into wishlist asks
    item = {"what": "FIDE live ratings API for blitz",
            "why": "Lichess differs ~50 pts in blitz",
            "estimated_value": "4-7% Brier improvement",
            "how_to_get": "Register at fide.com/developer (free)"}
    reporter.data_wishlist("chess", item, market_id="KXCHESSTT-CARLSEN")
    reporter.data_wishlist("chess", item, market_id="KXCHESSTT-OTHER")  # dup
    _drain_all(reporter)
    assert len(posts) == 1                       # second is deduped
    assert posts[0][0] == SYSTEM_URL             # system channel, not niche
    embed = posts[0][1]["embeds"][0]
    assert "new data source" in embed["title"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert "FIDE" in fields["What I need"]
    assert "fide.com" in fields["How to get it"]


def test_data_wishlist_skips_empty_what(reporter, posts):
    reporter.data_wishlist("chess", {"why": "no what"}, market_id="M1")
    _drain_all(reporter)
    assert posts == []


def test_discovery_complete_lists_series_with_method(reporter, posts):
    reporter.EMIT_DISCOVERY = True              # opt back into discovery embeds
    from discovery.market_discovery import DiscoveredMarket, SeriesMatch
    m = DiscoveredMarket(market_id="KXCHESSTT-1", event_ticker="KXCHESSTT-EVT",
                         series_ticker="KXCHESSTT", title="Carlsen TT",
                         niche="chess", volume=32000, yes_bid=0.14, yes_ask=0.16)
    sm = SeriesMatch(series_ticker="KXCHESSTT", title="Titled Tuesday",
                     category="Chess", method="llm", confidence=0.94,
                     reasoning="chess", markets=[m])
    reporter.discovery_complete("chess", [m], series_matched=[sm],
                                newly_classified=3)
    _drain_all(reporter)
    embed = posts[0][1]["embeds"][0]
    assert "1 markets across 1 series" in embed["title"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert "KXCHESSTT (llm 0.94)" in fields["Series matched (method)"]
    assert "newly classified" in fields["🆕 Newly classified"].lower()


def test_settlement_colors_by_pnl(reporter, posts):
    reporter.settlement("chess", "M1", True, pnl=4.2, prediction_prob=0.71)
    reporter.settlement("chess", "M2", False, pnl=-3.0, prediction_prob=0.71)
    _drain_all(reporter)
    win, loss = posts[0][1]["embeds"][0], posts[1][1]["embeds"][0]
    assert win["color"] == dr.GOOD
    assert loss["color"] == dr.BAD
    assert "correct" in win["fields"][0]["value"]
    assert "wrong" in loss["fields"][0]["value"]
