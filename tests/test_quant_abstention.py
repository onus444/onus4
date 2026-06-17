"""S4: quant abstention on unresolved subjects.

When the chess tournament-winner model can't resolve a subject it returns None
(abstain) instead of fabricating a 0.001 floor signal. The orchestrator then
runs the AI in standalone ("no quant baseline") mode, where the AI's estimate is
accepted at full range (the ±band only makes sense relative to a quant number).
When the AI can't run, the market is skipped — never a fabricated number.
"""

import pytest

from engine.ai_orchestrator import AIOrchestrator
from engine.prediction import AIAdjustment, Prediction
from venues.base import Market


def _market():
    return Market(market_id="KXCHESSTT-Z", venue="paper",
                  title="Will Someone win Titled Tuesday?",
                  yes_bid=0.04, yes_ask=0.07,
                  raw={"metadata": {"player_a": "Someone"}})


# -------------------------------------------------- standalone bounds
def test_standalone_accepts_full_range_estimate(config):
    """No quant baseline → the AI's probability is accepted at full range, NOT
    clamped to the quant ±band."""
    orch = AIOrchestrator(config)
    seed = Prediction(niche="chess", market_id="M", venue="paper",
                      quant_prob=0.5, model_name="ai_standalone",
                      confidence=0.0)
    adj = orch._apply_bounds(
        {"adjusted_probability": 0.12, "veto": False, "confidence": 0.4,
         "rationale": "from-scratch estimate"},
        seed, "model", 0, standalone=True)
    assert adj.applied_prob == pytest.approx(0.12)   # not clamped to 0.42
    assert not adj.clamped


def test_standalone_null_estimate_yields_no_baseline(config):
    """A null from-scratch estimate must NOT become a fabricated 0.5 coin flip —
    it signals 'no estimate' (None) so the caller skips the market (S4)."""
    orch = AIOrchestrator(config)
    seed = Prediction(niche="chess", market_id="M", venue="paper",
                      quant_prob=0.5, model_name="ai_standalone",
                      confidence=0.0)
    adj = orch._apply_bounds(
        {"adjusted_probability": None, "veto": False, "confidence": 0.3,
         "rationale": "no signal"},
        seed, "model", 0, standalone=True)
    assert adj.applied_prob is None


def test_standalone_null_estimate_skips_market(config, monkeypatch):
    """End-to-end: when the standalone AI declines to estimate, the market is
    skipped (None) rather than published at a fabricated 0.5."""
    config.ai_enabled = True
    orch = AIOrchestrator(config)
    monkeypatch.setattr(
        orch, "_run",
        lambda *a, **k: AIAdjustment(requested_prob=None, applied_prob=None,
                                     vetoed=False, rationale="no signal",
                                     confidence=0.3, model="m"))
    assert orch.orchestrate_standalone(_market(), niche=None) is None


# -------------------------------------------------- orchestrate_standalone
def test_standalone_disabled_returns_none(config):
    config.ai_enabled = False
    orch = AIOrchestrator(config)
    assert orch.orchestrate_standalone(_market(), niche=None) is None


def test_standalone_produces_prediction_without_crashing(config, monkeypatch):
    """ai enabled + a stubbed research run → a complete, no-baseline prediction
    flows out (the scan loop's 'quant abstained → AI standalone' branch)."""
    config.ai_enabled = True
    orch = AIOrchestrator(config)
    monkeypatch.setattr(
        orch, "_run",
        lambda *a, **k: AIAdjustment(requested_prob=0.2, applied_prob=0.2,
                                     vetoed=False, rationale="standalone",
                                     confidence=0.3, model="m"))
    pred = orch.orchestrate_standalone(_market(), niche=None)
    assert pred is not None
    assert pred.model_name == "ai_standalone"
    assert pred.features.get("quant_abstained") is True
    assert pred.final_prob == pytest.approx(0.2)
    assert pred.ai_adjustment is not None


def test_standalone_failure_returns_none(config, monkeypatch):
    config.ai_enabled = True
    orch = AIOrchestrator(config)
    monkeypatch.setattr(
        orch, "_run",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("api down")))
    assert orch.orchestrate_standalone(_market(), niche=None) is None


# ----------------------------- model falls back to a low field base-rate prior
def test_chess_model_uses_field_prior_on_unresolved_subject():
    """An unresolved tournament-winner subject must NOT drift to the 0.5
    standalone seed (the Artemiev failure). The model returns a STRUCTURAL field
    base-rate prior (~1/field_size) with floor confidence: a sane low anchor the
    edge engine never bets and the AI refines within its ±band — never a coin
    flip on a 500-player field."""
    from config.global_config import GlobalConfig
    from niches.chess.models.tournament_winner import (
        ChessTournamentWinnerModel,
    )
    from niches.chess.player_resolver import PlayerResolver
    from store.market_memory import MarketMemory

    mem = MarketMemory(":memory:")
    try:
        class NothingSource:
            name = "chesscom"

            def get(self, query):
                return []

        resolver = PlayerResolver(memory=mem, chesscom=NothingSource(),
                                  config=GlobalConfig())
        model = ChessTournamentWinnerModel(GlobalConfig())
        market = Market(market_id="KXCHESSTT-Q", venue="paper",
                        title="Will Ghostplayer win Titled Tuesday?",
                        raw={"metadata": {"player_a": "Ghost Player",
                                          "tournament": "Titled Tuesday"}})
        out = model.predict(market, market.raw["metadata"],
                            {"memory": mem, "player_resolver": resolver})
        assert out is not None
        assert out.quant_prob < 0.05            # a low single-digit base rate
        assert out.quant_prob > 0.0             # never an exact-0 fabrication
        assert out.confidence == pytest.approx(0.05)   # floored: tracked, not bet
        assert out.features["winrate_method"] == "field_prior_no_resolution"
    finally:
        mem.close()
