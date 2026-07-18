"""Sport-parameterized thesis repo: the WNBA ledger is the SAME machinery over
its own isolated tables — records/settles/aggregates never touch MLB's."""

from store.market_memory import MarketMemory


def _thesis(player, mtype, prob=0.6):
    return {"game_pk": 401736001, "player": player, "market_type": mtype,
            "side": "YES", "model_prob": prob, "line": 11.5,
            "market_prob": 0.55, "date_ct": "2026-07-13"}


def test_wnba_ledger_is_isolated_from_mlb():
    mem = MarketMemory(":memory:")
    try:
        mem.mlb_thesis.record(_thesis("Mlb Guy", "player_strikeouts"))
        mem.wnba_thesis.record(_thesis("Nneka Ogwumike", "wnba_player_points"))
        # Each ledger sees only its own sport's rows.
        assert mem.mlb_thesis.pending_game_pks() == [401736001]
        wnba_rows = mem.wnba_thesis.pending_for_game(401736001)
        assert [r["player"] for r in wnba_rows] == ["Nneka Ogwumike"]
        mlb_rows = mem.mlb_thesis.pending_for_game(401736001)
        assert [r["player"] for r in mlb_rows] == ["Mlb Guy"]
        # Settle + aggregate flows work identically on the WNBA tables.
        mem.wnba_thesis.settle(wnba_rows[0]["id"], True, 17.0)
        roi = mem.wnba_thesis.type_roi()
        assert roi and roi[0]["market_type"] == "wnba_player_points"
        assert mem.mlb_thesis.type_roi() == []          # MLB untouched
        # Rejections land in the sport's own table too.
        mem.wnba_thesis.record_rejection(
            {"game_pk": 1, "player": "X", "market_type": "wnba_player_points",
             "side": "YES"}, "thin_enrichment", date_ct="2026-07-13")
        assert mem.wnba_thesis.rejection_counts()["total"] == 1
        assert mem.mlb_thesis.rejection_counts()["total"] == 0
    finally:
        mem.close()


def test_feed_joins_resolve_the_sports_own_ledger():
    from output_feed.publisher import publish_game_angles
    mem = MarketMemory(":memory:")
    try:
        mem.wnba_thesis.record(_thesis("Nneka Ogwumike", "wnba_player_points"))
        row = mem.wnba_thesis.pending_for_game(401736001)[0]
        card = {"game_pk": 401736001, "player": "Nneka Ogwumike",
                "player_id": 1, "market_type": "wnba_player_points",
                "side": "YES", "line": 11.5, "line_label": "over 11.5 points",
                "confidence": 0.7, "headline": "h", "reasons": [],
                # Firmed (a market line calibrated it) — only firmed angles are
                # gradeable under the firm-up guard.
                "calibrated_prob": 0.64}
        publish_game_angles(mem, {"home_team": "ATL", "away_team": "LAS"},
                            [card], final=True, sport="wnba")
        mem.wnba_thesis.settle(row["id"], True, 17.0)
        pending = mem.output_feed.pending_results(sport="wnba")
        assert len(pending) == 1 and pending[0]["player"] == "Nneka Ogwumike"
        # The MLB-scoped join sees nothing of it.
        assert mem.output_feed.pending_results(sport="mlb") == []
        # An injection-shaped sport string degrades to the MLB table, safely.
        assert mem.output_feed.pending_results(sport="x; DROP TABLE y") == []
    finally:
        mem.close()
