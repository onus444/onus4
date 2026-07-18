"""The once-daily attribution run: computes one sport's report from its settled
evidence-joined sample, persists it under {sport}_attribution, runs at most
once per Central day, and degrades to None when stores are missing."""

from props_core.attribution_cycle import run_attribution_cycle
from store.market_memory import MarketMemory


def _seed_settled(mem, evidence, won=True, pk=901):
    """One settled receipt with evidence, via the real publish→settle→grade
    pipeline (mlb, the sport with the simplest ledger seeding)."""
    from niches.mlb.accuracy import build_receipt
    from output_feed import publish_game_angles, publish_results
    card = {"game_pk": pk, "player": "Some Player", "player_id": 8,
            "player_team": "PIT", "market_type": "player_total_bases",
            "side": "YES", "line": 1.5, "threshold_mode": "at_least",
            "headline": "BACK", "model_prob": 0.70, "calibrated_prob": 0.66,
            "confidence": 0.65,
            "expected_value": 2.4, "expected_stat": "total bases",
            "date_ct": "2026-07-16", "reasons": ["r"], "evidence": evidence}
    mem.mlb_thesis.record(card)
    publish_game_angles(mem, {"game_id": pk, "home_team": "H",
                              "away_team": "A",
                              "game_datetime": "2026-07-16T23:00:00Z"}, [card])
    row = mem.mlb_thesis.pending_for_game(pk)[0]
    mem.mlb_thesis.settle(row["id"], won, 3.0 if won else 0.0)
    receipts = [{**build_receipt(r), "angle_id": r["angle_id"],
                 "thesis_ledger_id": r["thesis_ledger_id"],
                 "settled_at": r["settled_at"]}
                for r in mem.output_feed.pending_results()]
    publish_results(mem, receipts)


def test_cycle_persists_the_report_and_guards_to_once_a_day():
    mem = MarketMemory(":memory:")
    try:
        _seed_settled(mem, {"pace_factor": 1.10})
        state = run_attribution_cycle(mem, sport="mlb")
        assert state is not None and state["settled"] == 1
        entry = state["factors"][0]
        assert entry["key"] == "pace_factor" and entry["n"] == 1
        assert "verdict" not in entry            # n=1 → honest numbers, no verdict
        assert state["dampeners"] == {}
        assert mem.system.get_system_state("mlb_attribution") == state

        # Same day again → the guard holds and the stored report stands.
        assert run_attribution_cycle(mem, sport="mlb") is None
        assert mem.system.get_system_state("mlb_attribution") == state
    finally:
        mem.close()


def test_feedback_dial_rides_into_ctx_only_when_the_flag_is_on(monkeypatch):
    """The dampeners feed back into the build ONLY behind the per-sport config
    flag (default OFF): the report always runs, pricing only moves when the
    dial is deliberately flipped."""
    import niches.basketball.niche as niche_mod
    from niches.basketball.niche import WNBANiche

    class _Espn:
        def get(self, q):
            return []

    class _CfgOff:
        the_odds_api_event_odds_enabled = False
        mlb_marketing_enabled = False

    class _CfgOn(_CfgOff):
        wnba_attribution_feedback_enabled = True

    monkeypatch.setattr(niche_mod, "get_source",
                        lambda name: _Espn() if name == "espn_api" else None)
    mem = MarketMemory(":memory:")
    try:
        mem.system.set_system_state("wnba_attribution", {
            "date_ct": "2026-07-17", "settled": 90, "factors": [],
            "misses": {}, "dampeners": {"pace_factor": 0.8}})

        n = WNBANiche(_CfgOff())
        n.memory, n.normalizers = mem, {}
        ctx = n._build_ctx(n._data(), [])
        assert "attribution_dampeners" not in ctx          # default OFF

        n = WNBANiche(_CfgOn())
        n.memory, n.normalizers = mem, {}
        ctx = n._build_ctx(n._data(), [])
        assert ctx["attribution_dampeners"] == {"pace_factor": 0.8}
    finally:
        mem.close()


def test_cycle_is_epoch_scoped_and_none_without_stores():
    mem = MarketMemory(":memory:")
    try:
        _seed_settled(mem, {"pace_factor": 1.10})     # rows carry no epoch
        state = run_attribution_cycle(mem, sport="wnba", epoch=2)
        assert state is not None
        assert state["settled"] == 0 and state["epoch"] == 2   # wrong sport/epoch
    finally:
        mem.close()
    assert run_attribution_cycle(None, sport="mlb") is None
