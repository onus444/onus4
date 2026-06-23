"""Post-settlement integrity feedback loop (#1)."""

from niches.mlb.audit_checks import mlb_audit_heuristics
from niches.mlb.settlement_audit import (STATE_KEY, evaluate_settlement,
                                         run_settlement_audit)
from store.market_memory import MarketMemory


def _boxscore(batter_id=592450, pitcher_id=694973):
    return {
        "confirmed": True,
        "home": {"pitcher_id": pitcher_id, "batting_order": [
            {"order": 3, "player_id": batter_id, "name": "Aaron Judge"}]},
        "away": {"pitcher_id": 592836, "batting_order": [
            {"order": 1, "player_id": 700, "name": "Other"}]},
    }


class _LedgerlessMemory(MarketMemory):
    pass


# ----------------------------------------------------- pure evaluation
def test_batter_in_box_score_no_finding():
    feats = {"market_type": "player_home_run", "matched_game_pk": 1,
             "subject_player_id": 592450}
    assert evaluate_settlement(feats, _boxscore()) is None


def test_batter_not_in_box_score_flags():
    feats = {"market_type": "player_home_run", "matched_game_pk": 1,
             "subject_player_id": 999999, "subject_player": "Ghost"}
    finding = evaluate_settlement(feats, _boxscore())
    assert finding["issue"] == "subject_not_in_box_score"


def test_pitcher_in_box_score_ok():
    feats = {"market_type": "player_strikeouts", "matched_game_pk": 1,
             "subject_player_id": 694973}
    assert evaluate_settlement(feats, _boxscore()) is None


def test_no_matched_game_flags():
    feats = {"market_type": "player_hits", "subject_player_id": 5}
    assert evaluate_settlement(feats, None)["issue"] == \
        "settled_without_matched_game"


def test_no_player_id_flags():
    feats = {"market_type": "player_hits", "matched_game_pk": 1}
    assert evaluate_settlement(feats, None)["issue"] == \
        "settled_without_player_id"


def test_unverifiable_lineup_no_false_positive():
    feats = {"market_type": "player_hits", "matched_game_pk": 1,
             "subject_player_id": 5}
    assert evaluate_settlement(feats, None) is None  # has pk+id, lineup unknown


def test_non_prop_ignored():
    assert evaluate_settlement({"market_type": "match_winner"}, None) is None


# ----------------------------------------------------- persistence + audit
class _API:
    def get_game_lineup(self, pk):
        return _boxscore()


def test_run_persists_and_audit_surfaces():
    mem = MarketMemory(":memory:")
    try:
        api = _API()
        # Two settled props whose subject isn't in the box score → mis-assoc.
        for mid in ("KXMLBHR-1", "KXMLBHR-2"):
            run_settlement_audit(mid, True, {
                "market_type": "player_home_run", "matched_game_pk": 1,
                "subject_player_id": 999999, "subject_player": "Ghost"},
                mem, api)
        state = mem.system.get_system_state(STATE_KEY)
        assert state["n_checked"] == 2
        assert len(state["findings"]) == 2
        # The auditor surfaces the accumulated mis-associations (a Kalshi-pricing
        # integrity check, so it runs with the trading pipeline enabled).
        import types
        findings = mlb_audit_heuristics(
            mem, _FakeLedger(),
            types.SimpleNamespace(kalshi_pipeline_enabled=True))
        assert any("mis-associated" in f.title for f in findings)
    finally:
        mem.close()


def test_run_clean_settlement_no_finding():
    mem = MarketMemory(":memory:")
    try:
        run_settlement_audit("KXMLBHR-9", True, {
            "market_type": "player_home_run", "matched_game_pk": 1,
            "subject_player_id": 592450}, mem, _API())
        state = mem.system.get_system_state(STATE_KEY)
        assert state["n_checked"] == 1
        assert state["findings"] == []
    finally:
        mem.close()


class _FakeLedger:
    def recent_predictions_with_ai(self, niche, since=0, limit=500):
        return []
