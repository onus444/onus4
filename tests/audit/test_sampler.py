"""Sampler: per_niche_n respected, category logic works, control is random."""

from __future__ import annotations

import random

from audit.sampler import select_audit_sample
from tests.audit.conftest import seed_prediction


def test_sample_respects_per_niche_n_per_category(mem, led):
    # 8 markets that all trip QUANT_NEAR_FLOOR (quant < 0.01) for one niche.
    for i in range(8):
        seed_prediction(mem, led, f"FLOOR-{i}", niche="chess", quant=0.005,
                        confidence=0.04, subject=f"Player{i}")
    sample = select_audit_sample(mem, led, ["chess"], per_niche_n=3,
                                 lookback_hours=24,
                                 rng=random.Random(0))
    floored = [s for s in sample if "QUANT_NEAR_FLOOR" in s["audit_reasons"]]
    # No more than per_niche_n picked for the category.
    assert 0 < len(floored) <= 3


def test_high_confidence_category_selected(mem, led):
    seed_prediction(mem, led, "HC-1", niche="chess", quant=0.7,
                    confidence=0.62, subject="Carlsen")
    sample = select_audit_sample(mem, led, ["chess"], per_niche_n=5,
                                 lookback_hours=24, rng=random.Random(1))
    cats = {c for s in sample for c in s["audit_reasons"]}
    assert "HIGH_CONFIDENCE" in cats


def test_ai_flagged_quant_bug_category(mem, led):
    seed_prediction(mem, led, "BUG-1", niche="chess", quant=0.4,
                    ai_rationale="the quant matched the wrong chess.com account",
                    subject="Carlsen")
    sample = select_audit_sample(mem, led, ["chess"], per_niche_n=5,
                                 lookback_hours=24, rng=random.Random(2))
    flagged = [s for s in sample if "AI_FLAGGED_QUANT_BUG" in s["audit_reasons"]]
    assert flagged and flagged[0]["market_id"] == "BUG-1"


def test_low_confidence_ai_override_category(mem, led):
    # AI moved quant by >0.05 with low confidence.
    seed_prediction(mem, led, "OVR-1", niche="chess", quant=0.40, final=0.49,
                    confidence=0.2, subject="Carlsen")
    sample = select_audit_sample(mem, led, ["chess"], per_niche_n=5,
                                 lookback_hours=24, rng=random.Random(3))
    cats = {c for s in sample for c in s["audit_reasons"]}
    assert "LOW_CONFIDENCE_AI_OVERRIDE" in cats


def test_new_subject_category(mem, led):
    # A subject with no settled calibration sample is NEW_SUBJECT.
    seed_prediction(mem, led, "NEW-1", niche="chess", quant=0.5,
                    subject="Unknownius", settled=False)
    sample = select_audit_sample(mem, led, ["chess"], per_niche_n=5,
                                 lookback_hours=24, rng=random.Random(4))
    cats = {c for s in sample for c in s["audit_reasons"]}
    assert "NEW_SUBJECT" in cats


def test_control_sample_is_drawn(mem, led):
    # A prediction that trips NO heuristic still gets eyes via CONTROL: settle a
    # subject first (kills NEW_SUBJECT), mid confidence, no override, mid quant.
    seed_prediction(mem, led, "SET-1", niche="chess", quant=0.5, final=0.5,
                    confidence=0.4, subject="Carlsen", settled=True)
    seed_prediction(mem, led, "CTRL-1", niche="chess", quant=0.5, final=0.5,
                    confidence=0.4, subject="Carlsen", settled=False)
    sample = select_audit_sample(mem, led, ["chess"], per_niche_n=5,
                                 lookback_hours=24, rng=random.Random(5))
    ids = {s["market_id"] for s in sample}
    assert "CTRL-1" in ids
    rec = next(s for s in sample if s["market_id"] == "CTRL-1")
    assert "CONTROL" in rec["audit_reasons"]


def test_empty_when_no_recent_predictions(mem, led):
    assert select_audit_sample(mem, led, ["chess", "cs2"]) == []


def test_excluded_niche_predictions_are_not_sampled(mem, led):
    # A niche whose prediction ledger is dormant (pipeline off) is excluded: its
    # stale predictions never reach the LLM auditor, while a live niche's do.
    seed_prediction(mem, led, "MLB-1", niche="mlb", quant=0.7,
                    confidence=0.62, subject="Judge")
    seed_prediction(mem, led, "CHS-1", niche="chess", quant=0.7,
                    confidence=0.62, subject="Carlsen")
    sample = select_audit_sample(mem, led, ["mlb", "chess"], per_niche_n=5,
                                 lookback_hours=24, rng=random.Random(7),
                                 exclude_niches={"mlb"})
    ids = {s["market_id"] for s in sample}
    assert "CHS-1" in ids        # live niche still audited
    assert "MLB-1" not in ids    # dormant niche's stale prediction skipped
