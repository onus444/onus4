"""E4 — the layer audit, verified against CODE rather than a plan.

Every intelligence/improvement layer MLB and the WNBA have must work for EPL
the day it registers. This file walks that list and proves it, so "the third
sport inherits the machine" is a test result, not a claim."""

from store.market_memory import MarketMemory


# ---------------------------------------------------------- registration
def test_the_sport_is_registered_end_to_end():
    from config.global_config import GlobalConfig
    from niches.registry import build_niches
    cfg = GlobalConfig()
    assert "epl" in cfg.enabled_niches
    n = build_niches(cfg)["epl"]
    assert n.name == "epl"
    # Its own isolated stores, resolved by the shared {sport}_* convention.
    mem = MarketMemory(":memory:")
    try:
        assert getattr(mem, "epl_thesis") is not None
        assert getattr(mem, "epl_players") is not None
        # …and they are genuinely separate tables from the other sports'.
        mem.epl_thesis.record({"game_pk": 1, "player": "X", "player_id": 1,
                               "market_type": "epl_player_shots",
                               "side": "YES", "line": 1.5,
                               "threshold_mode": "over", "model_prob": 0.6,
                               "confidence": 0.6})
        assert mem.epl_thesis.count() == 1
        assert mem.mlb_thesis.count() == 0 and mem.wnba_thesis.count() == 0
    finally:
        mem.close()


def test_the_config_block_ships_every_dial_OFF():
    from config import cfg_get
    from config.global_config import GlobalConfig
    cfg = GlobalConfig()
    # Learning dials and marketing OFF until EPL's own record earns them.
    for flag in ("epl_attribution_feedback_enabled",
                 "epl_data_confidence_enabled", "epl_marketing_enabled"):
        assert cfg_get(cfg, flag, None) is False, flag
    # The firm-up cutoff matches the contract the site is aligned to.
    assert cfg_get(cfg, "epl_firm_cutoff_minutes", None) == 60
    # Quality control starts STRICTER than basketball's (low-count stats).
    assert cfg_get(cfg, "epl_publish_min_edge", 0) >= 0.04


# ------------------------------------------------------- the learning loops
def _settled_epl_rows(mem, n=3):
    """n settled EPL angles carrying evidence — the learning loops' input."""
    from niches.soccer.epoch import MODEL_EPOCH
    from output_feed.publisher import (publish_game_angles, publish_results)
    from props_core.receipts import build_receipt
    for i in range(n):
        card = {"game_pk": 500 + i, "player": f"P{i}", "player_id": i,
                "player_team": "ARS", "market_type": "epl_player_shots",
                "side": "YES", "line": 1.5, "threshold_mode": "over",
                "headline": "h", "model_prob": 0.62, "calibrated_prob": 0.60,
                "confidence": 0.6, "expected_value": 2.2,
                "expected_stat": "shots", "reasons": ["r"],
                "model_epoch": MODEL_EPOCH,
                "evidence": {"game_script_factor": 1.12,
                             "layers_present": ["fpl", "consensus_line"]}}
        mem.epl_thesis.record({**card, "date_ct": "2026-08-21"})
        publish_game_angles(mem, {"game_id": 500 + i, "home_team": "ARS",
                                  "away_team": "COV",
                                  "game_datetime": "2026-08-21T19:00:00Z"},
                            [card], final=True, sport="epl")
        led = mem.epl_thesis.pending_for_game(500 + i)[0]
        mem.epl_thesis.settle(led["id"], i % 2 == 0, 3.0)
    receipts = [{**build_receipt(r), "angle_id": r["angle_id"],
                 "thesis_ledger_id": r["thesis_ledger_id"],
                 "settled_at": r["settled_at"]}
                for r in mem.output_feed.pending_results(sport="epl")]
    publish_results(mem, receipts, sport="epl")


def test_attribution_and_data_audit_grade_epl_from_its_first_settled_angle():
    from props_core.attribution_cycle import run_attribution_cycle
    from props_core.data_audit_cycle import run_data_audit_cycle
    mem = MarketMemory(":memory:")
    try:
        _settled_epl_rows(mem)
        # The results⨝evidence join carries EPL's factors and data ledger.
        rows = mem.output_feed.settled_with_evidence("epl", epoch=1)
        assert rows and rows[0]["evidence"]["game_script_factor"] == 1.12
        assert "fpl" in rows[0]["evidence"]["layers_present"]

        attr = run_attribution_cycle(mem, sport="epl", epoch=1)
        assert attr["settled"] == 3
        # Soccer's own factor is graded by the shared loop.
        assert any(f["key"] == "game_script_factor" for f in attr["factors"])
        assert mem.system.get_system_state("epl_attribution") == attr

        audit = run_data_audit_cycle(mem, sport="epl", epoch=1)
        assert {e["layer"] for e in audit["layers"]} == {"fpl",
                                                         "consensus_line"}
        assert mem.system.get_system_state("epl_data_audit") == audit
    finally:
        mem.close()


def test_the_soccer_factor_is_in_every_shared_surface():
    from output_feed.evidence import EVIDENCE_FIELDS, feed_evidence
    from props_core.attribution import FACTOR_SPECS
    from props_core.drivers import derive_drivers
    assert "game_script_factor" in EVIDENCE_FIELDS
    assert any(k == "game_script_factor" for k, _, _ in FACTOR_SPECS)
    # It rides the public evidence object and draws a "why" chip.
    public = feed_evidence({"evidence": {"game_script_factor": 1.15}})
    assert public["game_script_factor"] == 1.15
    chips = derive_drivers(public, side="YES")
    assert any(c["key"] == "game_script" for c in chips)


def test_the_weekly_autopsy_and_hypothesis_notes_cover_epl():
    from engine.hypothesis_notes import _SPORTS
    from props_core.autopsy import due_autopsy
    assert "epl" in _SPORTS
    mem = MarketMemory(":memory:")
    try:
        mem.system.set_system_state("epl_attribution", {
            "settled": 90,
            "factors": [{"key": "game_script_factor", "label": "Game script",
                         "n": 70, "predicted": 0.6, "realized": 0.55,
                         "gap": -0.05, "verdict": "unreliable"}],
            "misses": {"n": 20, "projection_misses": 15, "line_misses": 5,
                       "near_misses": 9, "blowout_misses": 4},
            "dampeners": {"game_script_factor": 0.875}})

        class _Cfg:
            pass
        specs = due_autopsy(mem, _Cfg(), 1_800_000_000.0, sport="epl",
                            epoch=1)
        assert specs and specs[0]["system"] is True
        body = specs[0]["embed"]["description"]
        assert "Game script" in body and "unreliable" in body
        assert "EPL" in specs[0]["embed"]["title"]
    finally:
        mem.close()


def test_the_firm_up_and_grading_guarantees_apply_to_epl():
    """The site-facing invariants: nothing unfirmed survives the cutoff, and
    an unfirmed angle can never be graded — for this sport too."""
    from props_core.firm_up import angles_to_void
    from props_core.firm_up_sweep import run_firm_up_sweep
    from output_feed.publisher import publish_game_angles

    class _Cfg:
        epl_firm_cutoff_minutes = 60
    mem = MarketMemory(":memory:")
    try:
        now = 1_800_000_000.0
        from datetime import datetime, timezone
        soon = datetime.fromtimestamp(now + 1800, timezone.utc).isoformat()
        publish_game_angles(mem, {"game_id": 77, "home_team": "ARS",
                                  "away_team": "COV",
                                  "game_datetime": soon},
                            [{"game_pk": 77, "player": "Unpriced",
                              "player_id": 3, "player_team": "ARS",
                              "market_type": "epl_player_shots",
                              "side": "YES", "line": 1.5,
                              "threshold_mode": "over", "headline": "h",
                              "model_prob": 0.6, "confidence": 0.6,
                              "reasons": []}],
                            final=True, sport="epl")
        rows = mem.output_feed.angles_for_game(77)
        assert angles_to_void(rows, now)           # past the cutoff, unfirmed
        assert run_firm_up_sweep(mem, _Cfg(), now, sport="epl") == 1
        assert all(r["invalidated"] for r in mem.output_feed.angles_for_game(77))
        # An unfirmed angle is never gradeable.
        assert mem.output_feed.pending_results(sport="epl") == []
    finally:
        mem.close()


def test_platform_stats_counts_epl_automatically():
    """The cumulative totals discover a new sport's ledger with no edit."""
    from output_feed.platform_stats import bump_platform_stats, platform_stats
    mem = MarketMemory(":memory:")
    try:
        mem.epl_thesis.record({"game_pk": 9, "player": "X", "player_id": 1,
                               "market_type": "epl_player_shots",
                               "side": "YES", "line": 1.5,
                               "threshold_mode": "over", "model_prob": 0.6,
                               "confidence": 0.6})
        bump_platform_stats(mem)
        s = platform_stats(mem)
        assert s["player_performances"] == 1 and s["games_analyzed"] == 1
    finally:
        mem.close()


def test_the_feed_route_serves_epl_with_no_route_change(tmp_path):
    """?sport=epl works because the route was built sport-agnostic — the
    third sport needed no server edit at all."""
    import pytest
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from output_feed import create_app
    from output_feed.publisher import publish_feed_snapshot

    path = str(tmp_path / "mem.sqlite")
    mem = MarketMemory(path)
    publish_feed_snapshot(mem, board={"as_of": 1.0, "games": []}, sport="epl")
    mem.close()

    client = TestClient(create_app(path))
    body = client.get("/feed?sport=epl").json()
    assert body["sport"] == "epl" and "disclaimer" in body
    # MLB's frozen v1 document is untouched by the new sport.
    assert client.get("/feed").json()["sport"] == "mlb"
