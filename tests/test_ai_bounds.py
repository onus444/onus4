"""The AI's authority bounds are enforced in code, not by trusting the model.

No API calls here: _apply_bounds is pure and is the part that matters.
"""

import pytest

from engine.ai_orchestrator import AIOrchestrator
from engine.prediction import Prediction


def make_prediction(p=0.60):
    return Prediction(niche="chess", market_id="M", venue="paper",
                      quant_prob=p, model_name="t")


@pytest.fixture
def orch(config):
    config.ai_max_abs_adjustment = 0.08
    return AIOrchestrator(config)


def test_adjustment_within_bounds_applies(orch):
    adj = orch._apply_bounds(
        {"adjusted_probability": 0.65, "veto": False, "confidence": 0.8,
         "rationale": "withdrawal rumor confirmed false"},
        make_prediction(0.60), "model", 2)
    assert adj.applied_prob == pytest.approx(0.65)
    assert not adj.clamped


def test_adjustment_clamped_to_band(orch):
    adj = orch._apply_bounds(
        {"adjusted_probability": 0.95, "veto": False, "confidence": 0.9,
         "rationale": "model is sure"},
        make_prediction(0.60), "model", 0)
    assert adj.applied_prob == pytest.approx(0.68)   # 0.60 + 0.08
    assert adj.clamped
    assert adj.requested_prob == pytest.approx(0.95)  # raw ask preserved for calibration


def test_downward_clamp(orch):
    adj = orch._apply_bounds(
        {"adjusted_probability": 0.10, "veto": False, "confidence": 0.9,
         "rationale": ""},
        make_prediction(0.60), "model", 0)
    assert adj.applied_prob == pytest.approx(0.52)   # 0.60 − 0.08


def test_null_means_no_change(orch):
    adj = orch._apply_bounds(
        {"adjusted_probability": None, "veto": False, "confidence": 0.5,
         "rationale": "nothing material found"},
        make_prediction(0.60), "model", 1)
    assert adj.applied_prob == pytest.approx(0.60)


def test_veto_respected_when_allowed(orch, config):
    config.ai_allow_veto = True
    adj = orch._apply_bounds(
        {"adjusted_probability": None, "veto": True, "confidence": 0.9,
         "rationale": "event postponed"},
        make_prediction(), "model", 1)
    assert adj.vetoed


def test_veto_ignored_when_disallowed(orch, config):
    config.ai_allow_veto = False
    adj = orch._apply_bounds(
        {"adjusted_probability": None, "veto": True, "confidence": 0.9,
         "rationale": "event postponed"},
        make_prediction(), "model", 1)
    assert not adj.vetoed


def test_disabled_ai_passes_prediction_through(config):
    config.ai_enabled = False
    orch = AIOrchestrator(config)
    p = make_prediction(0.6)
    out = orch.orchestrate(p, market=None)
    assert out.final_prob == pytest.approx(0.6)
    assert out.ai_adjustment is None


def test_api_failure_degrades_to_quant(config, monkeypatch):
    """If the Anthropic call blows up, we trade on quant alone — logged,
    never crashed."""
    config.ai_enabled = True
    orch = AIOrchestrator(config)
    monkeypatch.setattr(orch, "_run",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("api down")))
    p = make_prediction(0.6)
    out = orch.orchestrate(p, market=None)
    assert out.final_prob == pytest.approx(0.6)
    assert out.ai_adjustment is not None
    assert out.ai_adjustment.error == "api down"
