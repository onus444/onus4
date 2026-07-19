"""The data ledger: both sports stamp layers_present at build time, the stamp
rides the public evidence into the durable feed, and the settled join carries
it back to the audit — the record the data audit grades."""

from niches.basketball.data_ledger import layers_present as wnba_layers
from niches.mlb.data_ledger import stamp_layers
from output_feed.evidence import feed_evidence


def test_mlb_stamp_adapts_enrichment_and_detects_the_extras():
    ev = stamp_layers({
        "enrichment_present": ["lineup", "statcast", "rolling"],
        "market_prob": 0.55,                    # a consensus line priced it
        "park_factor": 1.04,
        "pitch_mix_k_factor": 1.05,
        "matchup_history": {"games": 6},
        "injury_status": "day-to-day",
    })
    assert ev["layers_present"] == ["consensus_line", "injury", "lineup",
                                    "matchup_history", "park", "pitch_mix",
                                    "rolling", "statcast"]
    # Idempotent: an existing stamp wins; input never mutated.
    again = stamp_layers(ev)
    assert again["layers_present"] == ev["layers_present"]
    assert stamp_layers(None) == {"layers_present": []}


def test_wnba_layers_derive_from_the_warm_ctx_not_factor_values():
    ctx = {"stat_env": {"x": 1}, "schedule_book": {"t": []},
           "injuries_by_team": {3: []}}
    b = {"margin": 6.5, "usage_by_name": {"a": 0.2}, "tonight_home": True}
    layers = wnba_layers(ctx, b, n_games=9, line_source="consensus")
    assert layers == ["consensus_line", "gamelog", "injuries", "odds_board",
                      "schedule", "stat_env", "usage_official", "venue_split"]
    # Cold ctx / thin log / fallback line → an honest short list.
    assert wnba_layers({}, {}, n_games=3, line_source="model") == []


def test_layers_ride_the_public_evidence_verbatim():
    card = {"evidence": {"pace_factor": 1.08,
                         "layers_present": ["gamelog", "stat_env"],
                         "private_thing": "dropped"}}
    public = feed_evidence(card)
    assert public["layers_present"] == ["gamelog", "stat_env"]
    assert public["pace_factor"] == 1.08 and "private_thing" not in public
    # Absent/empty ledgers stay absent — never faked.
    assert "layers_present" not in feed_evidence({"evidence": {}})


def test_stamps_flow_end_to_end_into_the_settled_join():
    from output_feed.publisher import publish_game_angles, publish_results
    from niches.mlb.accuracy import build_receipt
    from store.market_memory import MarketMemory
    mem = MarketMemory(":memory:")
    try:
        card = {"game_pk": 31, "player": "P", "player_id": 1,
                "player_team": "PIT", "market_type": "player_total_bases",
                "side": "YES", "line": 1.5, "threshold_mode": "at_least",
                "headline": "h", "model_prob": 0.7, "calibrated_prob": 0.66,
                "confidence": 0.6, "expected_value": 2.4,
                "expected_stat": "total bases", "date_ct": "2026-07-19",
                "reasons": ["r"],
                "evidence": stamp_layers({
                    "enrichment_present": ["lineup", "statcast"],
                    "market_prob": 0.6})}
        mem.mlb_thesis.record(card)
        publish_game_angles(mem, {"game_id": 31, "home_team": "H",
                                  "away_team": "A",
                                  "game_datetime": "2026-07-19T23:00:00Z"},
                            [card], final=True)
        led = mem.mlb_thesis.pending_for_game(31)[0]
        mem.mlb_thesis.settle(led["id"], True, 3.0)
        receipts = [{**build_receipt(r), "angle_id": r["angle_id"],
                     "thesis_ledger_id": r["thesis_ledger_id"],
                     "settled_at": r["settled_at"]}
                    for r in mem.output_feed.pending_results()]
        publish_results(mem, receipts)
        rows = mem.output_feed.settled_with_evidence("mlb")
        assert rows[0]["evidence"]["layers_present"] == \
            ["consensus_line", "lineup", "statcast"]
    finally:
        mem.close()
