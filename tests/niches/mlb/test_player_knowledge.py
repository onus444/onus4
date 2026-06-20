"""Persistent MLB player knowledge: the identity/stats crosswalk store, the
read-through knowledge layer, and its wiring into the match-winner model so a
starter named without an id still gets rated (the pitcher_adjustment=null fix).
"""

import types

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.player_names import normalize_player_name
from niches.mlb.team_resolver import MLBTeamResolver
from store.market_memory import MarketMemory


# --------------------------------------------------------------- name folding
def test_normalize_player_name():
    assert normalize_player_name("José Ramírez") == "jose ramirez"
    assert normalize_player_name("Ronald Acuña Jr.") == "ronald acuna"
    assert normalize_player_name("") == ""


# ------------------------------------------------------------------ the store
def _mem():
    return MarketMemory(":memory:")


def test_repo_identity_and_stats_roundtrip():
    mem = _mem()
    try:
        repo = mem.mlb_players
        repo.upsert_identity("freddy peralta", display_name="Freddy Peralta",
                             mlb_id=642547, team_id=158, position="P")
        row = repo.get_by_name("freddy peralta")
        assert row["mlb_id"] == 642547
        assert row["team_id"] == 158
        # Stats sharpen in place; identity is preserved.
        repo.upsert_stats("freddy peralta", fip=3.10, era=2.90, season=2026)
        row = repo.get_by_name("freddy peralta")
        assert row["fip"] == 3.10 and row["era"] == 2.90
        assert row["mlb_id"] == 642547      # not clobbered
        assert repo.get_by_mlb_id(642547)["name_key"] == "freddy peralta"
    finally:
        mem.close()


def test_repo_injury_persistence_and_clear():
    mem = _mem()
    try:
        repo = mem.mlb_players
        repo.set_injury("mike trout", status="IL-10", detail="calf",
                        team_id=108, display_name="Mike Trout")
        repo.set_injury("anthony rendon", status="IL-60", detail="oblique",
                        team_id=108)
        injuries = repo.team_injuries(108)
        assert {r["name_key"] for r in injuries} == {"mike trout",
                                                     "anthony rendon"}
        # A fresh feed lists only Trout → Rendon's stale injury clears.
        cleared = repo.clear_team_injuries(108, keep_name_keys=["mike trout"])
        assert cleared == 1
        assert {r["name_key"] for r in repo.team_injuries(108)} == {"mike trout"}
    finally:
        mem.close()


# ----------------------------------------------------------- knowledge layer
class _FakeAPI:
    def __init__(self, ids=None, pitchers=None):
        self._ids = ids or {}
        self._pitchers = pitchers or {}
        self.id_calls = 0
        self.stat_calls = 0

    def get_player_id(self, name):
        self.id_calls += 1
        return self._ids.get(name)

    def get_pitcher_season_stats(self, player_id, season=None):
        self.stat_calls += 1
        return self._pitchers.get(player_id)


def test_knowledge_resolves_id_from_name_and_caches():
    mem = _mem()
    try:
        api = _FakeAPI(ids={"Freddy Peralta": 642547},
                       pitchers={642547: {"FIP": 3.1, "ERA": 2.9,
                                          "season": 2026}})
        know = MLBPlayerKnowledge(mem.mlb_players, api)
        fip, era, rid = know.pitcher_fip_era("Freddy Peralta", None, 158)
        assert (fip, era, rid) == (3.1, 2.9, 642547)
        assert api.id_calls == 1 and api.stat_calls == 1
        # Second call serves cached stats — no new network.
        fip2, era2, rid2 = know.pitcher_fip_era("Freddy Peralta", None, 158)
        assert (fip2, era2, rid2) == (3.1, 2.9, 642547)
        assert api.stat_calls == 1          # stats served from the store
    finally:
        mem.close()


def test_knowledge_returns_none_when_unresolvable():
    mem = _mem()
    try:
        api = _FakeAPI(ids={}, pitchers={})
        know = MLBPlayerKnowledge(mem.mlb_players, api)
        fip, era, rid = know.pitcher_fip_era("Nobody Here", None, 158)
        assert (fip, era, rid) == (None, None, None)
        # The name is still remembered (identity accrues even without an id).
        assert mem.mlb_players.get_by_name("nobody here") is not None
    finally:
        mem.close()


# ----------------------------------------------------------- model wiring
class _ModelAPI:
    """Team + pitcher + name->id, no schedule probables."""

    def __init__(self):
        self._teams = {
            147: {"runs_scored": 700, "runs_allowed": 650, "games_played": 80},
            119: {"runs_scored": 690, "runs_allowed": 660, "games_played": 80}}
        self._ids = {"Ace A": 1, "Ace B": 2}
        self._pitchers = {1: {"player_id": 1, "ERA": 4.0, "FIP": 2.8, "IP": 100,
                              "season": 2026},
                          2: {"player_id": 2, "ERA": 3.9, "FIP": 4.5, "IP": 100,
                              "season": 2026}}

    def get_team_season_stats(self, team_id, season=None):
        return self._teams.get(team_id)

    def get_pitcher_season_stats(self, pid, season=None):
        return self._pitchers.get(pid)

    def get_player_id(self, name):
        return self._ids.get(name)

    def get_schedule(self, start, end=None):
        return []


def test_model_rates_pitchers_via_knowledge_when_ids_missing():
    mem = _mem()
    try:
        api = _ModelAPI()
        ctx = {"mlb_stats_api": api, "mlb_team_resolver": MLBTeamResolver(),
               "memory": mem,
               "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
               "data_sources_consulted": []}
        # Names present, NO ids stamped — the old path would go null; knowledge
        # resolves the ids from the names and prices the FIP gap.
        meta = {"subject_team": "NYY", "opponent_team": "LAD", "is_home": True,
                "probable_pitcher_subject": "Ace A",
                "probable_pitcher_opponent": "Ace B"}
        market = types.SimpleNamespace(market_id="KXMLBGAME-26JUN15LADNYY-NYY",
                                       venue="paper", yes_bid=None, yes_ask=None)
        pred = MLBMatchWinnerModel().predict(market, meta, ctx)
        assert pred is not None
        assert pred.features["pitcher_stat"] == "FIP"
        assert pred.features["pitcher_adjustment"] > 0   # subject's FIP edge
        # The crosswalk persisted, so the ids are now known for next time.
        assert mem.mlb_players.get_by_name("ace a")["mlb_id"] == 1
    finally:
        mem.close()
