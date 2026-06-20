"""MLB niche audit heuristics — player/team/game integrity police."""

import json

from audit.suggestion import Suggestion
from niches.mlb.audit_checks import mlb_audit_heuristics
from store.ledger import Ledger
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


def _led(tmp_path):
    p = str(tmp_path / "ledger.sqlite")
    return Ledger(p), p


class _FakeLedger:
    def __init__(self, rows):
        self._rows = rows

    def recent_predictions_with_ai(self, niche, since=0, limit=500):
        return self._rows


def test_flags_props_missing_matched_game():
    rows = [{
        "market_id": "KXMLBHR-1",
        "features_json": json.dumps({
            "market_type": "player_home_run",
            "subject_player": "Aaron Judge",
        }),
    }, {
        "market_id": "KXMLBHR-2",
        "features_json": json.dumps({
            "market_type": "player_home_run",
            "subject_player": "Mookie Betts",
        }),
    }]
    findings = mlb_audit_heuristics(None, _FakeLedger(rows))
    titles = [f.title for f in findings]
    assert any("without a matched game" in t for t in titles)


def test_flags_scratched_with_standing_bet(config, tmp_path):
    mem = _mem()
    led, _ = _led(tmp_path)
    try:
        mem.decisions.record_decision(
            "KXMLBHR-1", "mlb", "YES", 0.62, 0.7,
            summary="Over", key_points=["Test"])
        rows = [{
            "market_id": "KXMLBHR-1",
            "features_json": json.dumps({
                "market_type": "player_home_run",
                "player_scratched": True,
                "matched_game_pk": 1,
            }),
        }]
        findings = mlb_audit_heuristics(mem, _FakeLedger(rows))
        assert any("scratched" in f.title.lower() for f in findings)
    finally:
        mem.close()
        led.close()


def test_niche_audit_hook_delegates(config):
    from niches.mlb.niche import MLBNiche
    niche = MLBNiche(config)
    out = niche.audit_heuristics(None, _FakeLedger([]))
    assert isinstance(out, list)
