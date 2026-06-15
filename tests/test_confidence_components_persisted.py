"""S3: the aggregation method + adjustment basis land in a prediction's
confidence_components (so they're persisted via confidence_components_json and
visible on the calibration dashboard)."""

from engine.ai_orchestrator import AIOrchestrator
from engine.prediction import AIAdjustment, Prediction


def _orch(config):
    return AIOrchestrator(config)


def _prediction(conf=0.05):
    return Prediction(niche="cs2", market_id="M", venue="paper",
                      quant_prob=0.5, model_name="m", confidence=conf,
                      confidence_components={"feature_completeness": 0.8,
                                             "overall": conf})


def test_refined_adjustment_records_method_and_basis(config):
    orch = _orch(config)
    pred = _prediction(0.05)
    adj = AIAdjustment(requested_prob=0.6, applied_prob=0.6, vetoed=False,
                       rationale="roster confirmed", confidence=0.55,
                       evidence_used=("roster confirmed", "recent form 4-1"),
                       ai_adjustment_basis="evidence_backed")
    orch._finalize_confidence(pred, adj)
    assert pred.confidence_components["aggregation_method"] == "ai_refined"
    assert pred.confidence_components["ai_adjustment_basis"] == "evidence_backed"
    # The original quant breakdown is preserved alongside the aggregation.
    assert pred.confidence_components["feature_completeness"] == 0.8
    assert pred.confidence > 0.05      # no longer floored


def test_errored_run_leaves_quant_confidence(config):
    orch = _orch(config)
    pred = _prediction(0.2)
    adj = AIAdjustment(requested_prob=None, applied_prob=0.5, vetoed=False,
                       rationale="", error="api down")
    orch._finalize_confidence(pred, adj)
    assert pred.confidence == 0.2
    assert "aggregation_method" not in pred.confidence_components
