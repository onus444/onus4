"""Calibration math + the ledger→report pipeline, including AI attribution."""

import pytest

from engine.prediction import AIAdjustment, Prediction
from store.calibration import brier, build_report, calibration_buckets, log_loss
from store.feedback import fit_platt


def test_brier_basics():
    assert brier([(1.0, 1), (0.0, 0)]) == 0.0
    assert brier([(0.5, 1), (0.5, 0)]) == 0.25
    assert brier([]) is None


def test_log_loss_punishes_confident_wrong():
    confident_wrong = log_loss([(0.99, 0)])
    mild_wrong = log_loss([(0.6, 0)])
    assert confident_wrong > mild_wrong


def test_buckets():
    pairs = [(0.1, 0), (0.15, 0), (0.9, 1), (0.95, 1)]
    buckets = calibration_buckets(pairs, n_buckets=5)
    los = [b["lo"] for b in buckets]
    assert 0.0 in los and 0.8 in los
    for b in buckets:
        assert b["n"] == 2


def _seed(ledger, prediction_id, market_id, quant, final, outcome,
          requested=None):
    p = Prediction(niche="chess", market_id=market_id, venue="paper",
                   quant_prob=quant, model_name="t",
                   prediction_id=prediction_id)
    p.final_prob = final
    if requested is not None:
        p.ai_adjustment = AIAdjustment(requested_prob=requested,
                                       applied_prob=final, vetoed=False,
                                       rationale="test")
    ledger.record_prediction(p)
    ledger.record_outcome(market_id, "paper", outcome)


def test_report_separates_quant_and_final(ledger):
    # AI moved 0.6 → 0.7 and the outcome was YES: AI helped.
    _seed(ledger, "p1", "M1", quant=0.6, final=0.7, outcome=True, requested=0.7)
    # AI moved 0.6 → 0.5 and the outcome was YES: AI hurt.
    _seed(ledger, "p2", "M2", quant=0.6, final=0.5, outcome=True, requested=0.5)
    # No AI intervention.
    _seed(ledger, "p3", "M3", quant=0.8, final=0.8, outcome=True)

    report = build_report(ledger, niche="chess")
    assert report.n == 3
    assert report.ai_adjusted_count == 2
    assert report.ai_helped_count == 1
    assert report.ai_hurt_count == 1
    assert report.quant_brier is not None and report.final_brier is not None


def test_report_empty_ledger(ledger):
    report = build_report(ledger, niche="chess")
    assert report.n == 0
    assert report.summary_lines()


def test_platt_fixes_systematic_overconfidence():
    # A model that says 0.9 when truth is 0.7, and 0.1 when truth is 0.3.
    pairs = [(0.9, 1)] * 7 + [(0.9, 0)] * 3 + [(0.1, 0)] * 7 + [(0.1, 1)] * 3
    platt = fit_platt(pairs)
    before = log_loss(pairs)
    after = log_loss([(platt(p), y) for p, y in pairs])
    assert after < before
    # The map should pull 0.9 down toward 0.7.
    assert 0.6 < platt(0.9) < 0.85


def test_realized_pnl_yes_and_no(ledger):
    from venues.base import Fill, Side
    # YES win: 10 @ 0.4 → +6.0 minus 0.1 fee
    ledger.record_fill(Fill(order_id="o1", market_id="W", side=Side.YES,
                            quantity=10, price=0.4, fee=0.1, is_maker=True,
                            venue="paper"))
    ledger.record_outcome("W", "paper", True)
    # NO loss: 10 NO @ yes-eq 0.4 (cost 0.6) and YES settles → −6.0
    ledger.record_fill(Fill(order_id="o2", market_id="L", side=Side.NO,
                            quantity=10, price=0.4, fee=0.0, is_maker=True,
                            venue="paper"))
    ledger.record_outcome("L", "paper", True)
    assert ledger.realized_pnl() == pytest.approx(6.0 - 0.1 - 6.0)
