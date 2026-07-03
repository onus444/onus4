"""Per-scan angle throughput metrics — the observability signal that makes an
empty/degraded cycle visible for an angle-mode niche (no meaningless 'zero
predictions')."""

import json

from niches.mlb.angle_metrics import compute_angle_metrics


def _env(status, cards=(), final=True):
    return {"status": status, "cards": list(cards), "final": final}


def test_counts_ready_empty_and_angles():
    store = {
        "1": _env("ready", [{"player": "A"}, {"player": "B"}]),
        "2": _env("empty", []),
        "3": _env("ready", [{"player": "C"}], final=False),
    }
    m = compute_angle_metrics(
        store, games_in_window=3, published_today=2,
        rejection_counts={"total": 4, "by_reason": {"scratched:injury": 4}},
        recent_angles=[], updated_at=100.0)
    assert m["games_with_angles"] == 2
    assert m["games_no_angles"] == 1
    assert m["angles_cached"] == 3
    assert m["games_finalized"] == 2          # env 3 is not final
    assert m["angles_published_today"] == 2
    assert m["angles_suppressed_total"] == 4
    assert m["angles_suppressed_by_reason"] == {"scratched:injury": 4}
    assert m["empty_cycle"] is False


def test_empty_cycle_flag_fires_on_in_window_but_nothing_built():
    m = compute_angle_metrics(
        {}, games_in_window=8, published_today=0,
        rejection_counts={}, recent_angles=[], updated_at=1.0)
    assert m["empty_cycle"] is True
    assert m["games_in_window"] == 8 and m["angles_cached"] == 0


def test_no_empty_cycle_when_slate_is_empty():
    # Off-day / no games in window is not an alert — nothing was expected.
    m = compute_angle_metrics(
        {}, games_in_window=0, published_today=0,
        rejection_counts={}, recent_angles=[], updated_at=1.0)
    assert m["empty_cycle"] is False


def test_thin_rate_read_from_recent_angle_evidence():
    recent = [
        {"evidence_json": json.dumps(
            {"validation_flags": ["thin_enrichment:statcast"]})},
        {"evidence_json": json.dumps({"validation_flags": []})},
        {"evidence_json": json.dumps(
            {"validation_flags": ["thin_enrichment:umpire", "lineup_not_confirmed"]})},
        {"evidence_json": None},
    ]
    m = compute_angle_metrics(
        {}, games_in_window=1, published_today=1, rejection_counts={},
        recent_angles=recent, updated_at=1.0)
    assert m["thin_recent"] == 2
    assert m["thin_recent_sample"] == 4
