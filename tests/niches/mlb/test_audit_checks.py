"""MLB niche audit heuristics — angle-quality first; legacy Kalshi checks gated."""

import json
import types

from niches.mlb.audit_checks import mlb_audit_heuristics
from store.ledger import Ledger
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


def _led(tmp_path):
    p = str(tmp_path / "ledger.sqlite")
    return Ledger(p), p


def _kalshi_on():
    return types.SimpleNamespace(kalshi_pipeline_enabled=True)


def _kalshi_off():
    return types.SimpleNamespace(kalshi_pipeline_enabled=False)


class _FakeLedger:
    def __init__(self, rows):
        self._rows = rows

    def recent_predictions_with_ai(self, niche, since=0, limit=500):
        return self._rows


# --------------------------------------------------------- angle-quality
def _angle(repo, *, name, pid, mtype, side, model_prob, outcome, evidence=None):
    # Unique player name per call (the ledger is idempotent per game+player+type).
    repo.record({"game_pk": 1, "player": name, "player_id": pid,
                 "market_type": mtype, "line": 1, "threshold_mode": "at_least",
                 "side": side, "model_prob": model_prob, "baseline": 0.3,
                 "conviction": 0.1, "confidence": 0.6, "edge": 0.1,
                 "date_ct": "2026-06-22", "evidence": evidence or {}})
    row = [r for r in repo.pending_for_game(1) if r["player"] == name][-1]
    if outcome is not None:
        repo.settle(row["id"], bool(outcome), 1.0)


def test_flags_overconfident_angle_type():
    mem = _mem()
    try:
        repo = mem.mlb_thesis
        # 25 YES home-run angles priced ~70% that almost never hit → over-confident.
        for i in range(25):
            _angle(repo, name=f"P{i}", pid=i, mtype="player_home_run",
                   side="YES", model_prob=0.70, outcome=(1 if i < 4 else 0))
        findings = mlb_audit_heuristics(mem, _FakeLedger([]), _kalshi_off())
        assert any("over-confident" in f.title for f in findings)
    finally:
        mem.close()


def test_unprofitable_check_flags_money_losers_not_low_winrate():
    from niches.mlb.audit_checks import _unprofitable_angle_types
    rows = [
        # A 16%-win home-run longshot that's +22% ROI — a GOOD bet, must NOT flag.
        {"market_type": "player_home_run", "side": "YES", "bets": 50,
         "roi": 0.22, "win_rate": 0.16},
        # A higher win rate but negative ROI — genuinely losing money, MUST flag.
        {"market_type": "player_hits", "side": "YES", "bets": 50,
         "roi": -0.18, "win_rate": 0.45},
    ]
    out = _unprofitable_angle_types(rows)
    assert len(out) == 1
    assert "player_hits" in out[0].evidence_summary
    assert "player_home_run" not in out[0].evidence_summary


def test_flags_angles_made_without_player_id():
    mem = _mem()
    try:
        repo = mem.mlb_thesis
        for i in range(12):
            _angle(repo, name=f"N{i}", pid=None, mtype="player_hits",
                   side="YES", model_prob=0.6, outcome=None)
        findings = mlb_audit_heuristics(mem, _FakeLedger([]), _kalshi_off())
        assert any("resolved player id" in f.title for f in findings)
    finally:
        mem.close()


def test_angle_checks_quiet_on_small_sample():
    mem = _mem()
    try:
        repo = mem.mlb_thesis
        _angle(repo, name="Solo", pid=1, mtype="player_hits", side="YES",
               model_prob=0.6, outcome=1)
        findings = mlb_audit_heuristics(mem, _FakeLedger([]), _kalshi_off())
        assert not any("over-confident" in f.title for f in findings)
    finally:
        mem.close()


# ------------------------------------------------- legacy (Kalshi-on only)
def test_legacy_checks_off_by_default():
    rows = [{"market_id": "KXMLBHR-1",
             "features_json": json.dumps({"market_type": "player_home_run",
                                          "subject_player": "Aaron Judge"})},
            {"market_id": "KXMLBHR-2",
             "features_json": json.dumps({"market_type": "player_home_run",
                                          "subject_player": "Mookie Betts"})}]
    # Kalshi off → the legacy "without a matched game" check does not fire.
    off = mlb_audit_heuristics(None, _FakeLedger(rows), _kalshi_off())
    assert not any("without a matched game" in f.title for f in off)
    # Kalshi on → it does.
    on = mlb_audit_heuristics(None, _FakeLedger(rows), _kalshi_on())
    assert any("without a matched game" in f.title for f in on)


def test_niche_audit_hook_delegates(config):
    from niches.mlb.niche import MLBNiche
    niche = MLBNiche(config)
    out = niche.audit_heuristics(None, _FakeLedger([]))
    assert isinstance(out, list)
