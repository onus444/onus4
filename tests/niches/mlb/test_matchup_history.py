"""Per-pair matchup history: the repo accumulates settled props, the niche helper
maps prop identity to keys + blends with shrinkage, and the prop models read the
pair record (shrinking their baseline) and write it back at settlement.
"""

import types

from niches.mlb.matchup import build_matchup_patch
from niches.mlb.matchup_history import blend, pair_keys, record_prop_outcome
from niches.mlb.models.pitcher_strikeouts import MLBPitcherStrikeoutsModel
from niches.mlb.player_names import normalize_player_name
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


# ------------------------------------------------------------------ repo
def test_repo_accumulates_games_and_yes_count():
    mem = _mem()
    try:
        repo = mem.mlb_matchup
        for outcome in (True, False, True):
            repo.record_result("paul skenes", "team:20", "team",
                               "player_strikeouts", outcome, line=6.5, game_pk=1)
        rec = repo.get_pair("paul skenes", "team:20", "team",
                            "player_strikeouts")
        assert rec["games"] == 3
        assert rec["yes_count"] == 2
        assert rec["last_line"] == 6.5
        assert mem.mlb_matchup.purge_all() == 1
        assert repo.get_pair("paul skenes", "team:20", "team",
                             "player_strikeouts") is None
    finally:
        mem.close()


# --------------------------------------------------------------- helper
def test_pair_keys_pitcher_vs_team_and_batter_vs_pitcher():
    pk = pair_keys("player_strikeouts", "Paul Skenes",
                   {"opponent_team_id": 20})
    assert pk == (normalize_player_name("Paul Skenes"), "team:20", "team")

    bk = pair_keys("player_home_run", "Aaron Judge",
                   {"opposing_pitcher_name": "Jose Berrios"})
    assert bk == (normalize_player_name("Aaron Judge"),
                  normalize_player_name("Jose Berrios"), "pitcher")

    # No opponent → no key (model falls back to season rate).
    assert pair_keys("player_hits", "Someone", {}) is None


def test_blend_shrinks_toward_empirical_rate_with_sample():
    base = 0.50
    # One game barely moves; many games move a lot toward the 1.0 emp rate.
    p1, info1 = blend(base, {"games": 1, "yes_count": 1})
    p_many, info_many = blend(base, {"games": 40, "yes_count": 40})
    assert base < p1 < p_many
    assert info_many["weight"] > info1["weight"]
    # No history → unchanged, no info.
    p0, info0 = blend(base, None)
    assert p0 == base and info0 is None


# ---------------------------------------------------------------- models
class _PitchAPI:
    def get_player_id(self, name):
        return 694973 if "skenes" in (name or "").lower() else None

    def get_pitcher_season_stats(self, pid, season=None):
        if pid == 694973:
            return {"player_id": pid, "K9": 11.5, "IP": 90.0,
                    "games_started": 15, "HR9": 0.8}
        return None

    def get_team_season_stats(self, team_id, season=None):
        return {"team_id": team_id, "bat_k_pct": 0.27}


def _ctx(mem):
    return {"memory": mem, "mlb_stats_api": _PitchAPI(), "normalizers": {},
            "data_sources_consulted": []}


def _market(mid="KXMLBSO-26JUN20-SKENES"):
    return types.SimpleNamespace(market_id=mid, venue="paper")


def test_strikeout_model_blends_and_records_pair():
    mem = _mem()
    try:
        model = MLBPitcherStrikeoutsModel()
        # Seed a strong empirical history (always under) vs this lineup.
        for _ in range(30):
            mem.mlb_matchup.record_result("paul skenes", "team:20", "team",
                                          "player_strikeouts", False, line=6.5)
        base_meta = {"market_type": "player_strikeouts",
                     "subject_player_name": "Paul Skenes", "threshold": 6.5,
                     "opponent_team_id": 20}
        hist = mem.mlb_matchup.get_pair("paul skenes", "team:20", "team",
                                        "player_strikeouts")
        no_hist = model.predict(_market(), dict(base_meta), _ctx(mem)).quant_prob
        with_hist = model.predict(
            _market(), {**base_meta, "matchup_history": hist},
            _ctx(mem)).quant_prob
        # The all-under history pulls the over-prob DOWN.
        assert with_hist < no_hist

        # The settlement hook records a new game against the pair.
        pred = model.predict(_market(), dict(base_meta), _ctx(mem))
        before = mem.mlb_matchup.get_pair("paul skenes", "team:20", "team",
                                          "player_strikeouts")["games"]
        model.update_from_outcome(
            {"features": pred.features}, True, _ctx(mem))
        after = mem.mlb_matchup.get_pair("paul skenes", "team:20", "team",
                                         "player_strikeouts")["games"]
        assert after == before + 1
    finally:
        mem.close()


def test_build_matchup_patch_adds_history_for_pitcher_prop():
    mem = _mem()
    try:
        mem.mlb_matchup.record_result("paul skenes", "team:20", "team",
                                      "player_strikeouts", True, line=6.5)
        meta = {"market_type": "player_strikeouts",
                "subject_player_name": "Paul Skenes", "opponent_team_id": 20}
        patch = build_matchup_patch(meta, _ctx(mem))
        assert patch.get("matchup_history", {}).get("games") == 1
    finally:
        mem.close()
