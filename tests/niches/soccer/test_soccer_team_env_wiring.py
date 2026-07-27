"""M2: the opponent table reaching the model.

Three seams, one per test group: the attacker's per-stat factor, the keeper's
real workload (which replaced a flat 4.5 for everyone), and his own save rate
read from FPL. Plus the loop that keeps the table warm — a finished match is
folded into the store by the scan itself, at no extra fetch cost.
"""

from datetime import timedelta

import niches.soccer.niche as niche_mod
from niches.soccer.team_env import (LEAGUE_DEFAULT, build_team_env,
                                    empty_store, record_match)
from niches.soccer.thesis import _keeper_workload, build_game_angles
from store.market_memory import MarketMemory
from tests.niches.soccer.test_epl_niche import _NOW, _Espn, _Fpl, _niche
from tests.niches.soccer.test_soccer_thesis import _GAME, _ctx, _keeper

_ARSENAL, _COVENTRY = 359, 372


def _env(sot_for_arsenal, sot_for_coventry, matches=6):
    """A warm table where Arsenal generate one SOT volume and Coventry
    another, played out over enough matches to be trusted."""
    store = empty_store()
    for i in range(matches):
        store = record_match(
            store,
            {"game_id": f"g{i}", "home_team": "Arsenal",
             "away_team": "Coventry City", "home_team_id": _ARSENAL,
             "away_team_id": _COVENTRY},
            [{"team_id": _ARSENAL, "sot": sot_for_arsenal, "sh": 18,
              "goals": 3},
             {"team_id": _COVENTRY, "sot": sot_for_coventry, "sh": 5,
              "goals": 0}])
    return build_team_env(store)


# ------------------------------------------------------- the keeper's workload

def test_the_keeper_no_longer_faces_a_flat_league_average():
    """The headline fix. Same keeper, same everything — only the side in front
    of him differs, and the prop must differ with it."""
    env = _env(sot_for_arsenal=9.0, sot_for_coventry=1.0)
    facing_arsenal = _keeper_workload(
        _keeper(opponent="Arsenal", opp_sot_per90=None), env)
    facing_coventry = _keeper_workload(
        _keeper(opponent="Coventry City", opp_sot_per90=None), env)
    assert facing_coventry < LEAGUE_DEFAULT["sot"] < facing_arsenal


def test_a_cold_table_gives_the_keeper_no_workload_at_all():
    """Matchday 1: no matches played, so we do not know what the side in
    front of him will face. The old flat 4.5 was a specific claim about a
    named keeper's afternoon built from nothing — it's gone, and the saves
    prop abstains until the table warms."""
    k = _keeper(opponent="Arsenal", opp_sot_per90=None)
    assert _keeper_workload(k, {}) is None
    assert _keeper_workload(k, None) is None


def test_the_saves_prop_abstains_rather_than_invent_either_half():
    """Both inputs must be real. A league-typical workload times a
    league-typical stopped share is a confident number containing no
    information about this keeper or this match."""
    from niches.soccer.prop_specs import PropInputs, spec_for
    saves = spec_for("saves")
    warm = PropInputs(position="GKP", minutes_share=1.0,
                      opp_sot_per90=5.0, save_rate=0.72)
    assert saves.lam_fn(warm) is not None
    # No opponent volume (cold table) → abstain.
    assert saves.lam_fn(PropInputs(position="GKP", minutes_share=1.0,
                                   opp_sot_per90=None, save_rate=0.72)) is None
    # No measured stopped share for THIS keeper → abstain.
    assert saves.lam_fn(PropInputs(position="GKP", minutes_share=1.0,
                                   opp_sot_per90=5.0, save_rate=None)) is None


def test_an_explicitly_supplied_workload_still_wins():
    """The seam stays open for a future source that measures this directly."""
    k = _keeper(opponent="Arsenal", opp_sot_per90=7.25)
    assert _keeper_workload(k, _env(9.0, 1.0)) == 7.25
    # An outfielder has no workload at all — the field isn't his.
    assert _keeper_workload({"position": "FWD", "opponent": "Arsenal"},
                            _env(9.0, 1.0)) is None


def test_the_workload_reaches_the_published_saves_prop():
    """End to end: the busier assignment produces the higher saves lean."""
    def _saves_expectation(opponent):
        angles = build_game_angles(
            _GAME, _ctx([_keeper(opponent=opponent, opp_sot_per90=None)],
                        opponent_env=_env(9.0, 1.0)))
        saves = [a for a in angles if a.market_type == "epl_player_saves"]
        assert saves, f"expected a saves prop vs {opponent}"
        return saves[0].evidence["expected_saves"]

    assert _saves_expectation("Arsenal") > _saves_expectation("Coventry City")


# ------------------------------------------------------- the attacker's factor

def test_an_attacker_reads_what_his_opponent_allows_not_what_they_generate():
    """The two lenses must not be crossed: Coventry GENERATE almost nothing
    but ALLOW a great deal, so a striker facing them is up, not down."""
    from niches.soccer.thesis import _opp_factor
    env = _env(sot_for_arsenal=9.0, sot_for_coventry=1.0)
    # Coventry concede the 9 that Arsenal generate → generous.
    assert _opp_factor(env, "Coventry City", "sot") > 1.0
    # Arsenal concede the 1 that Coventry manage → stingy.
    assert _opp_factor(env, "Arsenal", "sot") < 1.0
    assert _opp_factor({}, "Coventry City", "sot") == 1.0


# ------------------------------------------------------------ the save rate

def test_the_keeper_save_rate_is_read_from_his_own_fpl_record():
    """saves ÷ (saves + goals_conceded) — no new source, no scraping."""
    from niches.soccer.squad import _save_rate
    assert _save_rate({"position": "GKP", "saves": 90,
                       "goals_conceded": 30}) == 0.75
    # Outfielders have no save rate, and neither does an unplayable record.
    assert _save_rate({"position": "FWD", "saves": 0,
                       "goals_conceded": 0}) is None
    assert _save_rate({"position": "GKP", "saves": 90}) is None
    # A thin sample is refused, so the model uses the league rate not a fluke.
    assert _save_rate({"position": "GKP", "saves": 4,
                       "goals_conceded": 1}) is None


def test_the_fpl_source_carries_goals_conceded():
    from data_sources.fpl_api import FPLSource
    rows = FPLSource(None).normalize({"kind": "bootstrap", "data": {
        "element_types": [{"id": 1, "singular_name_short": "GKP"}],
        "elements": [{"id": 1, "web_name": "Keeper", "team": 1,
                      "element_type": 1, "saves": 110,
                      "goals_conceded": 44}]}})
    assert rows[0]["saves"] == 110 and rows[0]["goals_conceded"] == 44
    from niches.soccer.squad import _save_rate
    assert _save_rate(rows[0]) == 0.7143


# ------------------------------------------------------------- the warm loop

def test_a_scan_folds_finished_matches_into_the_store_and_reads_it_back(
        monkeypatch):
    """The table warms from boxes the engine already fetches: a final in the
    scan's look-back window is recorded once, and the next scan prices with
    it. No extra requests, and no double counting."""
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))
        n = _niche(monkeypatch, mem, espn, _Fpl())

        # Nothing has finished yet → the store stays cold and the table empty.
        n.due_notifications(_NOW.timestamp())
        assert mem.system.get_system_state("epl_team_env") in (None, {})

        # The match finishes with a real box. It ages out of today's board but
        # stays in the look-back window, which is exactly what feeds the table.
        espn.status = "STATUS_FULL_TIME"
        espn.box = [
            {"team": {"id": "359"}, "roster": [
                {"athlete": {"id": "355", "displayName": "Kai Havertz"},
                 "stats": [{"name": "appearances", "displayValue": "1"},
                           {"name": "shotsOnTarget", "displayValue": "6"},
                           {"name": "totalShots", "displayValue": "9"}]}]},
            {"team": {"id": "372"}, "roster": [
                {"athlete": {"id": "500", "displayName": "Ben Wilson"},
                 "stats": [{"name": "appearances", "displayValue": "1"},
                           {"name": "shotsOnTarget", "displayValue": "1"},
                           {"name": "totalShots", "displayValue": "3"}]}]}]
        n.due_notifications(_NOW.timestamp())

        store = mem.system.get_system_state("epl_team_env")
        assert store["seen"] == ["401879301"]
        assert store["clubs"]["arsenal"]["for"]["sot"] == 6
        assert store["clubs"]["coventrycity"]["against"]["sot"] == 6

        # A re-scan sees the same final again and must not double count it.
        n.due_notifications(_NOW.timestamp())
        assert mem.system.get_system_state("epl_team_env")["seen"] == \
            ["401879301"]

        # And the table is what the build context now carries.
        ctx = n._build_ctx(n._data(), [], _NOW.timestamp())
        assert ctx["opponent_env"]["arsenal"]["generated"]["sot"] > 0
    finally:
        mem.close()


def test_the_warm_table_shows_up_as_a_data_layer(monkeypatch):
    """The data audit grades whether this new input earns its keep — which it
    can only do if 'opponent_env' is reported present when it's warm."""
    from niches.soccer.data_ledger import layers_present
    assert "opponent_env" in layers_present(
        {"opponent_env": _env(9.0, 1.0)}, {}, appearances=0,
        line_source="model")
    assert "opponent_env" not in layers_present(
        {"opponent_env": {}}, {}, appearances=0, line_source="model")
