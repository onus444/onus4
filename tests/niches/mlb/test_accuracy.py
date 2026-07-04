"""Angle receipts: projected vs actual, signed projection error, distance from
the called line, and the plain-language accuracy note — honest both ways. Plus
the per-type projection-accuracy memory (bias / MAE) on the thesis repo."""

from niches.mlb.accuracy import build_receipt
from store.market_memory import MarketMemory


def _row(**over):
    row = {"game_pk": 777, "date_ct": "2026-07-03", "player": "Esmerlyn Valdez",
           "market_type": "player_total_bases", "side": "YES", "line": 1.5,
           "threshold_mode": "at_least", "model_prob": 0.71, "confidence": 0.67,
           "expected_value": 5.3, "expected_stat": "total bases",
           "outcome": 1, "actual_value": 3.0}
    row.update(over)
    return row


def test_the_valdez_receipt_cleared_safe_line_despite_high_projection():
    # The trust frame: projected 5.3, got 3 — the point estimate ran +2.3 high,
    # but the SAFE 2+ line the system actually called still cleared by 1.
    r = build_receipt(_row())
    assert r["projected"] == 5.3 and r["actual"] == 3.0
    assert r["projection_error"] == 2.3          # + = projection ran high
    assert r["line_label"] == "2+ total bases"
    assert r["cleared_by"] == 1.0                # actual 3 vs the 2 it clears at
    assert r["call_hit"] is True and r["event_hit"] is True
    assert r["note"] == ("Projected 5.3 total bases; called 2+ total bases; "
                         "he got 3 — cleared by 1.")


def test_honest_miss_reads_plainly():
    r = build_receipt(_row(outcome=0, actual_value=1.0))
    assert r["call_hit"] is False
    assert r["projection_error"] == 4.3
    assert r["cleared_by"] == -1.0
    assert r["note"] == ("Projected 5.3 total bases; called 2+ total bases; "
                         "he got 1 — missed the line by 1.")


def test_fade_receipts_speak_fade_language():
    held = build_receipt(_row(side="NO", expected_value=0.8, outcome=1,
                              actual_value=1.0))
    assert held["call_hit"] is True and held["event_hit"] is False
    assert held["note"] == ("Projected 0.8 total bases; faded 2+ total bases; "
                            "he got 1 — the fade held.")
    missed = build_receipt(_row(side="NO", expected_value=0.8, outcome=0,
                                actual_value=4.0))
    assert missed["note"].endswith("he got 4 — the fade missed.")


def test_over_under_line_uses_the_half_line_distance():
    r = build_receipt(_row(market_type="player_strikeouts", side="YES",
                           line=5.5, threshold_mode="over",
                           expected_value=7.1, expected_stat="K",
                           outcome=1, actual_value=8.0))
    assert r["line_label"] == "over 5.5 strikeouts"
    assert r["cleared_by"] == 2.5
    assert r["projection_error"] == -0.9         # projection ran LOW


def test_old_rows_without_projection_degrade_to_line_only():
    r = build_receipt(_row(expected_value=None, expected_stat=None))
    assert r["projected"] is None and r["projection_error"] is None
    assert r["note"] == "called 2+ total bases; he got 3 — cleared by 1."


def test_unsettled_or_ungraded_rows_yield_no_receipt():
    assert build_receipt(_row(outcome=None)) is None
    assert build_receipt(_row(actual_value=None)) is None


# ------------------------------------------- the projection-accuracy memory
def _thesis(pk, expected, actual, market_type="player_total_bases"):
    return ({"game_pk": pk, "player": f"P{pk}", "player_id": pk,
             "market_type": market_type, "line": 1.5,
             "threshold_mode": "at_least", "side": "YES", "model_prob": 0.5,
             "baseline": 0.4, "conviction": 0.1, "date_ct": "2026-07-03",
             "expected_value": expected, "expected_stat": "total bases"},
            actual)


def test_projection_bias_and_mae_accumulate_per_type():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        # TB projections consistently HIGH: (5.3->3), (4.0->2), (3.7->2.0).
        for pk, (card, actual) in enumerate(
                [_thesis(1, 5.3, 3.0), _thesis(2, 4.0, 2.0),
                 _thesis(3, 3.7, 2.0)], start=1):
            repo.record(card)
            row = repo.pending_for_game(card["game_pk"])[0]
            # expected_value survived the write as a first-class column.
            assert row["expected_value"] == card["expected_value"]
            repo.settle(row["id"], True, actual)
        acc = repo.type_projection_accuracy()
        assert len(acc) == 1
        tb = acc[0]
        assert tb["market_type"] == "player_total_bases" and tb["games"] == 3
        assert tb["bias"] == 2.0                 # runs exactly +2.0 high here
        assert tb["mae"] == 2.0
        # Rows without a projection (old rows) are simply excluded.
        old, actual = _thesis(9, None, 1.0, market_type="player_hits")
        repo.record(old)
        row = repo.pending_for_game(9)[0]
        repo.settle(row["id"], True, actual)
        assert all(a["market_type"] != "player_hits"
                   for a in repo.type_projection_accuracy())
    finally:
        mem.close()


# ------------------------------------------- confidence-tier hit rates (trust)
def test_confidence_hit_rates_bucket_by_tier():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        # high (>=0.70): 2 settled, 2 wins; medium (>=0.45): 2 settled, 1 win.
        cards = [(_thesis(1, 5.3, 3.0)[0], 0.80, 1),
                 (_thesis(2, 4.0, 2.0)[0], 0.74, 1),
                 (_thesis(3, 3.7, 2.0)[0], 0.55, 1),
                 (_thesis(4, 3.7, 2.0)[0], 0.50, 0)]
        for card, conf, won in cards:
            card = {**card, "confidence": conf}
            repo.record(card)
            row = repo.pending_for_game(card["game_pk"])[0]
            repo.settle(row["id"], bool(won), card["expected_value"])
        rates = repo.confidence_hit_rates()
        by_tier = {r["tier"]: r for r in rates}
        assert [r["tier"] for r in rates] == ["high", "medium"]   # ordered
        assert by_tier["high"]["games"] == 2 and by_tier["high"]["hit_rate"] == 1.0
        assert by_tier["medium"]["games"] == 2 and by_tier["medium"]["hit_rate"] == 0.5
    finally:
        mem.close()
