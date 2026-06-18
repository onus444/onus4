"""The fee math block in prediction embeds must match fees.py exactly —
no approximations, no hardcoding. These tests pin the rendered numbers to
the same fee functions the edge engine traded on."""

import pytest

import reporting.discord_reporter as dr
from edge.edge_engine import EdgeEngine
from edge.fees import fees_for
from engine.prediction import Prediction
from reporting.discord_reporter import DiscordReporter
from venues.base import Market


def make_market(bid, ask, title="Carlsen vs. Nakamura blitz", venue="paper"):
    return Market(market_id="MKT", venue=venue, title=title,
                  yes_bid=bid, yes_ask=ask)


def make_prediction(p):
    return Prediction(niche="chess", market_id="MKT", venue="paper",
                      quant_prob=p, model_name="test")


@pytest.fixture
def engine(config):
    return EdgeEngine(config)


def test_bet_block_values_match_fees_py(engine, config):
    # Model 0.634 vs 0.58/0.62: maker YES at the bid clears cushion +
    # coinflip extra (0.58 is inside the 0.40–0.60 band).
    decision = engine.evaluate(make_prediction(0.634),
                               make_market(0.58, 0.62), bankroll=1000)
    assert decision.accepted
    block = DiscordReporter._fee_math_block(decision)

    fees = fees_for("paper")
    maker_fee = fees.per_contract(0.58, is_maker=True)
    taker_fee = fees.per_contract(0.62, is_maker=False)
    gross = 0.634 - 0.58
    net = gross - maker_fee
    required = config.edge_cushion + config.coinflip_extra_cushion

    assert f"−{maker_fee:.4f}" in block
    assert f"−{taker_fee:.4f}" in block
    assert f"{gross:+.4f}" in block
    assert f"Net edge:    {net:+.4f}" in block
    assert f"Required:     {required:.4f}" in block
    assert "✅ BET" in block
    # The displayed formula must multiply back to the exact fee.
    assert "(0.0175 × 0.580 × 0.420)" in block
    assert "← chosen" in block


def test_pass_block_values_match_fees_py(engine, config):
    # Model 0.60 vs 0.58/0.62: best execution is maker NO at the ask
    # (cost 1−0.62=0.38, outside the coinflip band) with net edge ≈ 0.0159
    # < required cushion 0.02 → PASS.
    decision = engine.evaluate(make_prediction(0.60),
                               make_market(0.58, 0.62), bankroll=1000)
    assert not decision.accepted
    block = DiscordReporter._fee_math_block(decision)

    fees = fees_for("paper")
    maker_fee = fees.per_contract(0.38, is_maker=True)
    net = (1 - 0.60) - 0.38 - maker_fee
    required = config.edge_cushion

    assert f"Net edge:    {net:+.4f}" in block
    assert "NO side" in block
    assert "⛔ PASS" in block
    assert f"< required {required:.4f}" in block
    assert "edge_below_cushion" in block


def test_coinflip_taker_marked_refused(engine):
    # 0.50/0.51 is deep in the band: the taker candidate must be flagged.
    decision = engine.evaluate(make_prediction(0.55),
                               make_market(0.50, 0.51), bankroll=1000)
    block = DiscordReporter._fee_math_block(decision)
    assert "[refused: coinflip band]" in block


def test_block_handles_missing_quotes(engine):
    decision = engine.evaluate(make_prediction(0.7),
                               make_market(None, None), bankroll=1000)
    block = DiscordReporter._fee_math_block(decision)
    assert "no_quotes" in block


def test_prediction_embed_compact_card(config, engine, monkeypatch):
    """Curated prediction cards: phone-friendly title + Call/Confidence fields."""
    sent = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(dr.requests, "post",
                        lambda url, json=None, timeout=None:
                        (sent.append((url, json)), _Resp())[1])
    config.discord_enabled = True
    config.discord_niche_webhooks = {"chess": "https://discord.test/chess"}
    reporter = DiscordReporter(config)
    reporter._autostart = False

    prediction = make_prediction(0.634)
    market = make_market(0.58, 0.62)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    reporter.prediction_made("chess", prediction, market, decision)
    for client in reporter._clients.values():
        client.drain_pending()

    assert sent[0][0] == "https://discord.test/chess"
    embed = sent[0][1]["embeds"][0]
    assert "CHESS" in embed["title"]
    assert "YES" in embed["title"]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert "Call" in fields
    assert "Confidence" in fields
    assert "Closes" in fields


def test_prediction_dedup_skips_unchanged_call(config, engine, monkeypatch):
    sent = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(dr.requests, "post",
                        lambda url, json=None, timeout=None:
                        (sent.append((url, json)), _Resp())[1])
    config.discord_enabled = True
    config.discord_niche_webhooks = {"chess": "https://discord.test/chess"}
    reporter = DiscordReporter(config)
    reporter._autostart = False

    prediction = make_prediction(0.634)
    market = make_market(0.58, 0.62)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    reporter.prediction_made("chess", prediction, market, decision)
    reporter.prediction_made("chess", prediction, market, decision)
    for client in reporter._clients.values():
        client.drain_pending()
    assert len(sent) == 1


def test_pass_embed_uses_warn_color(config, engine, monkeypatch):
    sent = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(dr.requests, "post",
                        lambda url, json=None, timeout=None:
                        (sent.append((url, json)), _Resp())[1])
    config.discord_enabled = True
    config.discord_niche_webhooks = {"chess": "https://discord.test/chess"}
    reporter = DiscordReporter(config)
    reporter._autostart = False

    prediction = make_prediction(0.60)
    market = make_market(0.58, 0.62)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    reporter.prediction_made("chess", prediction, market, decision)
    for client in reporter._clients.values():
        client.drain_pending()

    embed = sent[0][1]["embeds"][0]
    assert embed["color"] == dr.WARN
