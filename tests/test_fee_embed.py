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


def test_prediction_embed_carries_exact_fee_math(config, engine, monkeypatch):
    """End-to-end: prediction_made posts an embed whose fee field contains
    the edge engine's own numbers."""
    sent = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(dr.requests, "post",
                        lambda url, json=None, timeout=None:
                        (sent.append((url, json)), _Resp())[1])
    config.discord_enabled = True
    config.discord_system_webhook = "https://discord.test/system"
    config.discord_niche_webhooks = {"chess": "https://discord.test/chess"}
    reporter = DiscordReporter(config)
    reporter._autostart = False
    reporter.EMIT_PREDICTIONS = True            # opt back into prediction cards

    prediction = make_prediction(0.634)
    market = make_market(0.58, 0.62)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    reporter.prediction_made("chess", prediction, market, decision)
    for client in reporter._clients.values():
        client.drain_pending()

    assert sent[0][0] == "https://discord.test/chess"
    embed = sent[0][1]["embeds"][0]
    assert embed["color"] == dr.GOOD            # accepted → green
    fee_field = next(f for f in embed["fields"] if f["name"] == "Fee math")
    fees = fees_for("paper")
    assert f"−{fees.per_contract(0.58, is_maker=True):.4f}" in fee_field["value"]
    assert fee_field["inline"] is False         # full-width block
    # Decision row shows the same un-rounded net edge as the fee math block.
    chosen = decision.detail["fee_math"]["chosen"]
    decision_field = next(f for f in embed["fields"] if f["name"] == "Decision")
    assert decision_field["value"].startswith("✅ BET")
    assert f"{chosen['net_edge']:+.4f}" in decision_field["value"]


def test_prediction_embed_shows_ai_reasoning(config, engine, monkeypatch):
    """The 'make the thinking visible' rows: reasoning paragraph + evidence."""
    from engine.prediction import AIAdjustment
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
    reporter.EMIT_PREDICTIONS = True            # opt back into prediction cards

    prediction = make_prediction(0.184)
    prediction.ai_adjustment = AIAdjustment(
        requested_prob=0.213, applied_prob=0.213, vetoed=False,
        rationale="blitz streak", confidence=0.78,
        reasoning_human="The implied 15c on Carlsen feels low given his "
                        "blitz dominance.",
        evidence_used=("Lichess rating 3247", "Memory: 47 past TT markets"))
    prediction.final_prob = 0.213
    market = make_market(0.14, 0.16)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    reporter.prediction_made("chess", prediction, market, decision)
    for client in reporter._clients.values():
        client.drain_pending()

    fields = {f["name"]: f["value"] for f in sent[0][1]["embeds"][0]["fields"]}
    assert "blitz dominance" in fields["💭 AI reasoning"]
    assert "Lichess rating 3247" in fields["Evidence used"]
    assert "0.78" in fields["AI confidence"]


def test_pass_embed_is_purple_with_pass_row(config, engine, monkeypatch):
    sent = []

    class _Resp:
        status_code = 204

    monkeypatch.setattr(dr.requests, "post",
                        lambda url, json=None, timeout=None:
                        (sent.append((url, json)), _Resp())[1])
    config.discord_enabled = True
    config.discord_system_webhook = "https://discord.test/system"
    config.discord_niche_webhooks = {"chess": "https://discord.test/chess"}
    reporter = DiscordReporter(config)
    reporter._autostart = False
    reporter.EMIT_PREDICTIONS = True            # opt back into prediction cards

    prediction = make_prediction(0.60)
    market = make_market(0.58, 0.62)
    decision = engine.evaluate(prediction, market, bankroll=1000)
    reporter.prediction_made("chess", prediction, market, decision)
    for client in reporter._clients.values():
        client.drain_pending()

    embed = sent[0][1]["embeds"][0]
    assert embed["color"] == dr.EDGE            # pass → purple
    decision_field = next(f for f in embed["fields"] if f["name"] == "Decision")
    assert decision_field["value"].startswith("⛔ PASS")
