"""The receipts half of the output_feed contract: settled published angles get
one immutable graded receipt each (projected vs actual + the accuracy note),
joined by angle_id; the feed exposes them plus per-game purchasable /
results_available flags; the read route serves them."""

import pytest

from niches.mlb.accuracy import build_receipt
from output_feed import build_feed, publish_game_angles, publish_results
from store.market_memory import MarketMemory


def _card(player="Esmerlyn Valdez", market_type="player_total_bases", pk=777):
    return {"game_pk": pk, "player": player, "player_id": 42,
            "player_team": "PIT", "market_type": market_type, "side": "YES",
            "line": 1.5, "threshold_mode": "at_least",
            "line_label": "2+ total bases",
            "headline": f"BACK — {player}", "model_prob": 0.71,
            # A market line firmed this angle (calibrated_prob set) — the
            # firm-up guard only grades firmed angles, and a real graded angle
            # always carries a calibrated price.
            "calibrated_prob": 0.68,
            "confidence": 0.67, "strength": "strong",
            "expected_value": 5.3, "expected_stat": "total bases",
            "date_ct": "2026-07-03",
            "reasons": ["a reason"], "evidence": {"validation_flags": []}}


def _game(pk=777):
    return {"game_id": pk, "home_team": "Washington Nationals",
            "away_team": "Pittsburgh Pirates",
            "game_datetime": "2026-07-03T22:45:00Z"}


def _publish_and_settle(mem, card, actual=3.0, won=True):
    """The real pipeline order: record the ledger row, publish the angle
    (linking thesis_ledger_id), then settle the ledger row."""
    mem.mlb_thesis.record(card)
    publish_game_angles(mem, _game(card["game_pk"]), [card])
    row = mem.mlb_thesis.pending_for_game(card["game_pk"])[0]
    mem.mlb_thesis.settle(row["id"], won, actual)


def _grade_pending(mem):
    """What the niche's _publish_receipts does: grade + publish the pending."""
    receipts = []
    for row in mem.output_feed.pending_results():
        rec = build_receipt(row)
        if rec:
            receipts.append({**rec, "angle_id": row["angle_id"],
                             "thesis_ledger_id": row["thesis_ledger_id"],
                             "settled_at": row["settled_at"]})
    return publish_results(mem, receipts)


def test_settled_published_angle_earns_exactly_one_receipt():
    mem = MarketMemory(":memory:")
    try:
        _publish_and_settle(mem, _card(), actual=3.0, won=True)
        # The join finds the settled-but-unreceipted angle …
        pending = mem.output_feed.pending_results()
        assert len(pending) == 1
        assert pending[0]["expected_value"] == 5.3
        assert _grade_pending(mem) == 1
        # … the receipt is durable, joined by angle_id, accuracy-framed …
        results = mem.output_feed.results_for_game(777)
        assert len(results) == 1
        r = results[0]
        angle = mem.output_feed.angles_for_game(777)[0]
        assert r["angle_id"] == angle["angle_id"]
        assert r["projected"] == 5.3 and r["actual"] == 3.0
        assert r["projection_error"] == 2.3 and r["cleared_by"] == 1.0
        assert "cleared by 1" in r["note"]
        # … idempotent: the join is empty and a re-grade appends nothing.
        assert mem.output_feed.pending_results() == []
        _grade_pending(mem)
        assert mem.output_feed.result_count() == 1
    finally:
        mem.close()


def test_unsettled_angles_owe_no_receipt():
    mem = MarketMemory(":memory:")
    try:
        card = _card()
        mem.mlb_thesis.record(card)
        publish_game_angles(mem, _game(), [card])   # published, NOT settled
        assert mem.output_feed.pending_results() == []
        assert _grade_pending(mem) == 0
    finally:
        mem.close()


def test_feed_carries_results_flags_and_projection_accuracy():
    mem = MarketMemory(":memory:")
    try:
        _publish_and_settle(mem, _card(), actual=3.0, won=True)
        _grade_pending(mem)
        board = {"as_of": 1.0, "games": [
            {"game_pk": 777, "home_team": "Washington Nationals",
             "away_team": "Pittsburgh Pirates", "state": "final",
             "theses": [{"x": 1}], "theses_status": "ready",
             "theses_reason": "", "intel": []},
            {"game_pk": 888, "home_team": "A", "away_team": "B",
             "state": "pregame", "theses": [], "theses_status": None,
             "theses_reason": "", "intel": []},
        ]}
        feed = build_feed(mem, board=board)
        g777, g888 = feed["games"]
        # purchasable = ready angles to sell; 888 has nothing yet.
        assert g777["purchasable"] is True and g777["results_available"] is True
        assert g888["purchasable"] is False and g888["results_available"] is False
        # The rolling receipts block rides the feed (free tier).
        assert feed["results"][0]["player"] == "Esmerlyn Valdez"
        assert feed["results"][0]["call_hit"] is True
        # And the track record now grades the point estimates too.
        pa = feed["track_record"]["projection_accuracy"]
        assert pa[0]["market_type"] == "player_total_bases"
        assert pa[0]["bias"] == 2.3
    finally:
        mem.close()


def test_settled_with_evidence_joins_receipts_to_their_reasons():
    mem = MarketMemory(":memory:")
    try:
        # An angle published WITH evidence factors, then settled — the
        # attribution learner's input row: outcome + the reasons, joined.
        card = _card()
        card["model_epoch"] = 2
        card["evidence"] = {"pace_factor": 1.08, "rest_factor": 0.96,
                            "not_public": "dropped by the evidence contract"}
        _publish_and_settle(mem, card, actual=3.0, won=True)
        _grade_pending(mem)

        rows = mem.output_feed.settled_with_evidence("mlb")
        assert len(rows) == 1
        r = rows[0]
        assert r["call_hit"] == 1 and r["model_prob"] == 0.71
        assert r["evidence"] == {"pace_factor": 1.08, "rest_factor": 0.96}
        assert r["cleared_by"] is not None and r["projected"] == 5.3

        # Epoch scoping: the current epoch sees it, a different one doesn't,
        # and the wrong sport sees nothing.
        assert len(mem.output_feed.settled_with_evidence("mlb", epoch=2)) == 1
        assert mem.output_feed.settled_with_evidence("mlb", epoch=3) == []
        assert mem.output_feed.settled_with_evidence("wnba") == []
    finally:
        mem.close()


def test_settled_with_evidence_degrades_to_empty_dict_on_old_rows():
    mem = MarketMemory(":memory:")
    try:
        _publish_and_settle(mem, _card(), actual=3.0, won=True)  # no factors
        _grade_pending(mem)
        rows = mem.output_feed.settled_with_evidence("mlb")
        assert rows and rows[0]["evidence"] == {}
    finally:
        mem.close()


def test_results_route_serves_receipts_read_only(tmp_path):
    fastapi = pytest.importorskip("fastapi")  # noqa: F841
    from fastapi.testclient import TestClient
    from output_feed import create_app

    path = str(tmp_path / "mem.sqlite")
    mem = MarketMemory(path)
    _publish_and_settle(mem, _card(), actual=1.0, won=False)   # an honest miss
    _grade_pending(mem)
    mem.close()

    client = TestClient(create_app(path))
    body = client.get("/games/777/results").json()
    assert body["game_pk"] == 777 and "disclaimer" in body
    r = body["results"][0]
    assert r["call_hit"] is False
    assert "missed the line" in r["note"]
    # Not settled / unknown game → empty list, still 200 (meaningful state).
    empty = client.get("/games/999/results")
    assert empty.status_code == 200 and empty.json()["results"] == []
