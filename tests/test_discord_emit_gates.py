"""Discord emit gates (Sprint 8 follow-up): Discord is a sparse push channel now
that the dashboard owns the live prediction view. Per-prediction cards are
suppressed (but still logged); the pulse and daily summary still fire.
"""

import logging

import pytest

import reporting.discord_reporter as dr
from edge.edge_engine import EdgeEngine
from engine.prediction import Prediction
from reporting.discord_reporter import DiscordReporter
from venues.base import Market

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
    rep = DiscordReporter(config)
    rep._autostart = False
    return rep


def _drain(reporter):
    for client in reporter._clients.values():
        client.drain_pending()


def _prediction_and_decision(config):
    engine = EdgeEngine(config)
    prediction = Prediction(niche="chess", market_id="MKT", venue="paper",
                            quant_prob=0.634, model_name="test")
    market = Market(market_id="MKT", venue="paper",
                    title="Carlsen vs. Nakamura blitz", yes_bid=0.58,
                    yes_ask=0.62)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    return prediction, market, decision


# ----------------------------------------------------------- predictions
def test_prediction_on_by_default(reporter):
    assert reporter.EMIT_PREDICTIONS is True


def test_prediction_suppressed_when_disabled(reporter, posts, config, caplog):
    reporter.EMIT_PREDICTIONS = False
    prediction, market, decision = _prediction_and_decision(config)
    with caplog.at_level(logging.INFO, logger="reporting.discord_reporter"):
        reporter.prediction_made("chess", prediction, market, decision)
    _drain(reporter)
    assert posts == []
    assert any("suppressed from Discord" in r.getMessage()
               for r in caplog.records)


def test_prediction_emitted_when_enabled(reporter, posts, config):
    prediction, market, decision = _prediction_and_decision(config)
    reporter.prediction_made("chess", prediction, market, decision)
    _drain(reporter)
    assert len(posts) == 1
    assert posts[0][0] == CHESS_URL


def test_prediction_dedup_skips_repeat(reporter, posts, config):
    prediction, market, decision = _prediction_and_decision(config)
    reporter.prediction_made("chess", prediction, market, decision)
    reporter.prediction_made("chess", prediction, market, decision)
    _drain(reporter)
    assert len(posts) == 1


# ---------------------------------------------------------------- pulse
def test_pulse_always_sends(reporter, posts):
    assert reporter.EMIT_PULSE is True
    reporter.pulse({"mode": "PAPER", "venue": "paper", "cash": 1000,
                    "exposure": 0, "guardian": {}})
    _drain(reporter)
    assert len(posts) == 1
    assert posts[0][0] == SYSTEM_URL


def test_pulse_suppressed_when_disabled(reporter, posts):
    reporter.EMIT_PULSE = False
    reporter.pulse({"guardian": {}})
    _drain(reporter)
    assert posts == []


# -------------------------------------------------------- daily summary
def test_daily_summary_sends_once_when_triggered(reporter, posts):
    reporter.emit_daily_summary({
        "predictions": {"chess": 7, "cs2": 2},
        "bets": {"chess": 1},
        "ai_cost_usd": 0.42,
        "calibration": {"chess": {"brier": 0.19, "n": 12, "hit_rate": 0.6}},
    })
    _drain(reporter)
    assert len(posts) == 1
    assert posts[0][0] == SYSTEM_URL
    embed = posts[0][1]["embeds"][0]
    assert "Daily Summary" in embed["title"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert "chess: 7" in fields["Predictions made"]
    assert "$0.42" in fields["AI cost (today)"]
    assert "0.19" in fields["Calibration shift"]


def test_daily_summary_suppressed_when_disabled(reporter, posts):
    reporter.EMIT_DAILY_SUMMARY = False
    reporter.emit_daily_summary({"predictions": {"chess": 1}})
    _drain(reporter)
    assert posts == []


# --------------------------------------------- the always-on categories
def test_bets_and_settlements_on_by_default(reporter):
    assert reporter.EMIT_BETS is True
    assert reporter.EMIT_SETTLEMENTS is True
    assert reporter.EMIT_GUARDIAN is True
    assert reporter.EMIT_CAPABILITY is True


def test_discovery_and_prioritization_off_by_default(reporter):
    assert reporter.EMIT_DISCOVERY is False
    assert reporter.EMIT_PRIORITIZATION is False
    assert reporter.EMIT_DATA_WISHLIST is False
