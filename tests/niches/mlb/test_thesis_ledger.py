"""Thesis-type self-learning: the ledger repo, the pure outcome evaluator, the
box-score parser, and the settlement pass that ties them together."""

from data_sources.mlb_stats_api import _parse_player_box
from niches.mlb.slate import MLBSlate
from niches.mlb.thesis_outcomes import (actual_value, settle_thesis,
                                        thesis_won)
from niches.mlb.thesis_settlement import settle_due_theses
from store.market_memory import MarketMemory


# ------------------------------------------------------------------ the repo
def _thesis(game_pk=1, player="Big Slugger", pid=3,
            market_type="player_home_run", side="YES", line=1):
    return {"game_pk": game_pk, "player": player, "player_id": pid,
            "market_type": market_type, "line": line, "threshold_mode": "at_least",
            "side": side, "model_prob": 0.3, "baseline": 0.11, "conviction": 0.15,
            "date_ct": "2026-06-21"}


def test_record_is_idempotent_per_game_player_type():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        repo.record(_thesis())
        repo.record(_thesis())                      # same game/player/type
        assert repo.pending_game_pks() == [1]
        assert len(repo.pending_for_game(1)) == 1   # not double-counted
    finally:
        mem.close()


def test_settle_and_winrate_aggregation():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        # Three HR-FADE theses across games; two right, one wrong.
        for pk, won in ((1, True), (2, True), (3, False)):
            repo.record(_thesis(game_pk=pk, side="NO"))
            row = repo.pending_for_game(pk)[0]
            repo.settle(row["id"], won, actual_value="0")
        rel = repo.type_reliability("player_home_run", "NO")
        assert rel == {"games": 3, "wins": 2, "win_rate": 2 / 3}
        rates = repo.type_winrates()
        assert rates[0]["market_type"] == "player_home_run"
        assert rates[0]["games"] == 3 and rates[0]["wins"] == 2
        # Unproven bucket → neutral (None win_rate).
        assert repo.type_reliability("player_hits", "YES")["win_rate"] is None
    finally:
        mem.close()


def test_record_persists_evidence_and_key_columns():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        repo.record({**_thesis(side="NO"), "edge": -0.08, "confidence": 0.62,
                     "opposing_pitcher": "Soft Tosser", "kalshi_market_id": "KX-1",
                     "evidence": {"hr_per_pa": 0.002, "opp_pitcher_hr9": 0.7,
                                  "expected_hr": 0.03, "park_factor": 0.95}})
        row = repo.pending_for_game(1)[0]
        assert row["edge"] == -0.08 and row["confidence"] == 0.62
        assert row["opposing_pitcher"] == "Soft Tosser"
        assert row["kalshi_market_id"] == "KX-1"
        import json
        ev = json.loads(row["evidence_json"])
        assert ev["hr_per_pa"] == 0.002 and ev["opp_pitcher_hr9"] == 0.7
    finally:
        mem.close()


def test_settle_only_touches_pending_rows():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        repo.record(_thesis())
        rid = repo.pending_for_game(1)[0]["id"]
        repo.settle(rid, True, 1)
        repo.settle(rid, False, 0)                  # ignored — already settled
        assert repo.type_reliability("player_home_run", "YES")["wins"] == 1
    finally:
        mem.close()


# ------------------------------------------------- the pure outcome evaluator
def test_actual_value_reads_right_stat_group():
    stats = {"batting": {"homeRuns": 2, "hits": 3, "totalBases": 9},
             "pitching": {"strikeOuts": 8}}
    assert actual_value("player_home_run", stats) == 2.0
    assert actual_value("player_total_bases", stats) == 9.0
    # A strikeout thesis reads the PITCHING line, never the batter's own Ks.
    assert actual_value("player_strikeouts", stats) == 8.0


def test_thesis_won_semantics():
    # at_least HR 1: actual 1 → event happened.
    assert thesis_won("YES", 1, "at_least", 1) is True     # BACK, homered
    assert thesis_won("NO", 1, "at_least", 0) is True      # FADE, didn't homer
    assert thesis_won("NO", 1, "at_least", 1) is False     # FADE but homered
    # over 5.5 K: actual 8 → over.
    assert thesis_won("YES", 5.5, "over", 8) is True
    assert thesis_won("YES", 5.5, "over", 5) is False
    assert thesis_won("YES", 5.5, "over", None) is None    # unresolved → pending


def test_settle_thesis_returns_won_and_actual():
    won, actual = settle_thesis(
        _thesis(side="NO"), {"batting": {"homeRuns": 0, "hits": 1}})
    assert won is True and actual == 0.0


# ------------------------------------------------------ the box-score parser
def test_parse_player_box_finds_player_and_computes_total_bases():
    raw = {"home": {"players": {"ID3": {"stats": {"batting": {
        "homeRuns": 1, "hits": 2, "doubles": 1, "triples": 0, "rbi": 3,
        "runs": 1, "strikeOuts": 1}}}}},
        "away": {"players": {}}}
    line = _parse_player_box(raw, 3)
    # TB computed from the breakdown: 2 hits + 1 double + 3·(1 HR) = 6.
    assert line["batting"]["totalBases"] == 6
    assert line["batting"]["homeRuns"] == 1
    assert _parse_player_box(raw, 999) is None


# ------------------------------------------------------- the settlement pass
class _SettleAPI:
    def __init__(self, games, boxes):
        self._games, self._boxes = games, boxes

    def get_schedule(self, start, end=None):
        return self._games

    def get_player_game_stats(self, game_pk, player_id):
        return self._boxes.get((game_pk, player_id))


def test_settle_due_theses_settles_final_games_only():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.mlb_thesis
        repo.record(_thesis(game_pk=1, pid=3, side="NO"))   # final game
        repo.record(_thesis(game_pk=2, pid=4, side="YES"))  # still in progress
        api = _SettleAPI(
            games=[{"game_id": 1, "status": "Final",
                    "game_datetime": "2026-06-21T18:00:00Z"},
                   {"game_id": 2, "status": "In Progress",
                    "game_datetime": "2026-06-21T20:00:00Z"}],
            boxes={(1, 3): {"batting": {"homeRuns": 0, "hits": 1},
                            "pitching": {}}})
        slate = MLBSlate(api, now_fn=lambda: 1_781_000_000.0)
        n = settle_due_theses(mem, slate, {"mlb_stats_api": api})
        assert n == 1                                       # only the final game
        assert repo.pending_game_pks() == [2]               # in-progress untouched
        assert repo.type_reliability("player_home_run", "NO")["wins"] == 1
    finally:
        mem.close()
