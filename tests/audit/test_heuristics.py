"""Heuristics H1-H5 each fire on matching synthetic data and stay quiet on
data that doesn't match the pattern."""

from __future__ import annotations

import time

from audit.sampler import find_heuristic_suggestions
from tests.audit.conftest import seed_prediction


def _titles(findings):
    return [s.title for s in findings]


def test_h1_model_floors_confidence(mem, led):
    # 12 predictions by one model, all confidence < 0.10 (>90%).
    for i in range(12):
        seed_prediction(mem, led, f"H1-{i}", niche="chess", quant=0.5,
                        confidence=0.02, subject=f"P{i}",
                        market_type="tournament_winner")
    findings = find_heuristic_suggestions(mem, led)
    assert any("floors confidence" in t for t in _titles(findings))


def test_h1_quiet_when_confidence_healthy(mem, led):
    for i in range(12):
        seed_prediction(mem, led, f"OK-{i}", niche="chess", quant=0.5,
                        confidence=0.55, subject=f"P{i}")
    findings = find_heuristic_suggestions(mem, led)
    assert not any("floors confidence" in t for t in _titles(findings))


def test_excluded_niche_rows_dropped_from_global_heuristics(mem, led):
    # 12 MLB predictions that would trip H1, but MLB's pipeline is dormant. With
    # MLB excluded, its stale rows are dropped from the cross-niche feed, so H1
    # stays quiet — the niche is judged by audit_heuristics instead, not here.
    for i in range(12):
        seed_prediction(mem, led, f"DEAD-{i}", niche="mlb", quant=0.5,
                        confidence=0.02, subject=f"P{i}",
                        market_type="player_home_run")
    fires = find_heuristic_suggestions(mem, led)
    assert any("floors confidence" in t for t in _titles(fires))
    quiet = find_heuristic_suggestions(mem, led, exclude_niches={"mlb"})
    assert not any("floors confidence" in t for t in _titles(quiet))


def test_h2_ai_fighting_quant(mem, led):
    # >50 predictions with avg |final-quant| > 0.04.
    for i in range(60):
        seed_prediction(mem, led, f"H2-{i}", niche="cs2", quant=0.40,
                        final=0.47, confidence=0.5, subject=f"T{i}",
                        market_type="match_winner")
    findings = find_heuristic_suggestions(mem, led)
    assert any("fights the cs2 quant" in t for t in _titles(findings))


def test_h2_quiet_with_small_shift(mem, led):
    for i in range(60):
        seed_prediction(mem, led, f"H2b-{i}", niche="cs2", quant=0.40,
                        final=0.405, confidence=0.5, subject=f"T{i}")
    findings = find_heuristic_suggestions(mem, led)
    assert not any("fights the cs2 quant" in t for t in _titles(findings))


def test_h3_never_resolving_subject(mem, led):
    # Same subject predicted >5 times, never settled.
    for i in range(6):
        seed_prediction(mem, led, f"H3-{i}", niche="chess", quant=0.5,
                        subject="Ghostius", settled=False)
    findings = find_heuristic_suggestions(mem, led)
    assert any("never settles" in t for t in _titles(findings))


def test_h3_quiet_when_subject_settles(mem, led):
    for i in range(6):
        seed_prediction(mem, led, f"H3b-{i}", niche="chess", quant=0.5,
                        subject="Realius", settled=(i == 0))
    findings = find_heuristic_suggestions(mem, led)
    assert not any("never settles" in t and "Realius" in t
                   for t in _titles(findings))


def test_h4_unreliable_data_source(mem, led):
    # >30% of a niche's predictions carry empty features.
    for i in range(10):
        seed_prediction(mem, led, f"H4-{i}", niche="cs2", quant=0.5,
                        subject=f"T{i}", features={} if i < 5 else {"x": 1})
    findings = find_heuristic_suggestions(mem, led)
    assert any("no features" in t for t in _titles(findings))


def test_h4_quiet_when_features_present(mem, led):
    for i in range(10):
        seed_prediction(mem, led, f"H4b-{i}", niche="cs2", quant=0.5,
                        subject=f"T{i}", features={"x": 1})
    findings = find_heuristic_suggestions(mem, led)
    assert not any("no features" in t for t in _titles(findings))


def test_h5_ai_raising_hand(mem, led):
    now = time.time()
    for i in range(4):
        seed_prediction(mem, led, f"H5-{i}", niche="chess", quant=0.5,
                        ai_rationale="resolver returned a stub account",
                        subject=f"P{i}", created_at=now)
    findings = find_heuristic_suggestions(mem, led)
    assert any("flagging upstream bug" in t for t in _titles(findings))


def test_h5_quiet_below_threshold(mem, led):
    now = time.time()
    for i in range(2):
        seed_prediction(mem, led, f"H5b-{i}", niche="chess", quant=0.5,
                        ai_rationale="stub account", subject=f"P{i}",
                        created_at=now)
    findings = find_heuristic_suggestions(mem, led)
    assert not any("flagging upstream bug" in t for t in _titles(findings))


# ----------------------------------------------------------------- H6
def _seed_resolved_decision(mem, market_id, market_type, probability,
                            outcome_yes, niche="chess"):
    """A settled market + a committed, resolved decision of a given shape."""
    seed_prediction(mem, _LED_SINK, market_id, niche=niche, quant=probability,
                    final=probability, subject="Carlsen",
                    market_type=market_type)
    mem.record_decision(market_id=market_id, niche=niche, direction="YES",
                        probability=probability, confidence=0.3,
                        quant_model=f"{niche}_{market_type}_v2")
    mem.resolve_decisions(market_id, outcome_yes=outcome_yes)


_LED_SINK = None  # set per-test below


def test_h6_decision_quality_drift_fires(mem, led):
    global _LED_SINK
    _LED_SINK = led
    # head_to_head decisions: called right, low brier (well-calibrated).
    for i in range(6):
        _seed_resolved_decision(mem, f"H2H-{i}", "match_winner",
                                probability=0.9, outcome_yes=True)
    # large_field decisions: confidently wrong, high brier.
    for i in range(6):
        _seed_resolved_decision(mem, f"LF-{i}", "tournament_winner",
                                probability=0.9, outcome_yes=False)
    findings = find_heuristic_suggestions(mem, led)
    assert any("decisions drift" in t for t in _titles(findings))


def test_h6_quiet_when_types_are_close(mem, led):
    global _LED_SINK
    _LED_SINK = led
    # Both types well-calibrated → no actionable drift.
    for i in range(6):
        _seed_resolved_decision(mem, f"A-{i}", "match_winner",
                                probability=0.85, outcome_yes=True)
    for i in range(6):
        _seed_resolved_decision(mem, f"B-{i}", "tournament_winner",
                                probability=0.85, outcome_yes=True)
    findings = find_heuristic_suggestions(mem, led)
    assert not any("decisions drift" in t for t in _titles(findings))
