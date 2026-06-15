"""S3: AI adjustments are classified into evidence_backed / information_free /
declined so calibration can track them separately."""

from engine.ai_orchestrator import AIOrchestrator
from engine.calibration_memory import (
    DECLINED,
    EVIDENCE_BACKED,
    INFORMATION_FREE,
    classify_adjustment_basis,
)
from engine.prediction import Prediction


def test_declined_when_below_threshold():
    assert classify_adjustment_basis(["x"], 0.0) == DECLINED
    assert classify_adjustment_basis([], 0.02) == DECLINED


def test_evidence_backed_when_evidence_and_real_move():
    assert classify_adjustment_basis(
        ["roster confirmed", "form 4-1"], 0.06) == EVIDENCE_BACKED


def test_information_free_when_move_without_evidence():
    assert classify_adjustment_basis([], 0.06) == INFORMATION_FREE
    assert classify_adjustment_basis((), 0.05) == INFORMATION_FREE


def test_apply_bounds_sets_basis(config):
    orch = AIOrchestrator(config)
    pred = Prediction(niche="cs2", market_id="M", venue="paper",
                      quant_prob=0.5, model_name="m")
    # A real move with cited evidence → evidence_backed.
    adj = orch._apply_bounds(
        {"adjusted_probability": 0.57, "veto": False, "confidence": 0.6,
         "rationale": "r", "evidence_used": ["roster confirmed"]},
        pred, "model", 1)
    assert adj.ai_adjustment_basis == EVIDENCE_BACKED

    # A real move with NO evidence → information_free.
    adj2 = orch._apply_bounds(
        {"adjusted_probability": 0.57, "veto": False, "confidence": 0.6,
         "rationale": "vibes", "evidence_used": []},
        pred, "model", 0)
    assert adj2.ai_adjustment_basis == INFORMATION_FREE

    # No move → declined.
    adj3 = orch._apply_bounds(
        {"adjusted_probability": None, "veto": False, "confidence": 0.5,
         "rationale": ""},
        pred, "model", 0)
    assert adj3.ai_adjustment_basis == DECLINED
