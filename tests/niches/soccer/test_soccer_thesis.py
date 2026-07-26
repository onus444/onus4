"""The EPL thesis: every eligible prop priced per player, a keeper who only
gets a saves prop, players who won't be on the pitch getting NO prop at all,
the publish floor dropping filler, and the registry making a NEW prop a
one-entry addition."""

from niches.soccer.labels import SoccerLabels
from niches.soccer.league import EPL
from niches.soccer.thesis import _select_leans, build_game_angles

_GAME = {"game_id": "401879301"}


def _striker(name="Erling Haaland", pid=355, **kw):
    p = {"player": name, "player_id": pid, "team": "Manchester City",
         "position": "FWD", "is_home": True, "opponent": "Coventry City",
         "availability": "active", "avg_minutes": 88.0, "start_rate": 0.95,
         "appearances": 30,
         # Last season's real shape: elite scorer, high shot volume.
         "prior_totals": {"goal": 25.5, "shots": 100.0,
                          "shots_on_target": 45.0, "assists": 4.0},
         "prior_minutes": 2953.0,
         "fpl_record": {"id": pid}}
    p.update(kw)
    return p


def _keeper(name="Mads Hermansen", pid=281564, **kw):
    p = {"player": name, "player_id": pid, "team": "West Ham",
         "position": "GKP", "is_home": False, "opponent": "Arsenal",
         "availability": "active", "avg_minutes": 90.0, "start_rate": 1.0,
         "appearances": 30, "opp_sot_per90": 5.5, "save_rate": 0.72,
         "prior_totals": {}, "prior_minutes": 3420.0,
         "fpl_record": {"id": pid}}
    p.update(kw)
    return p


def _ctx(players, **kw):
    ctx = {"labels": SoccerLabels(EPL),
           "players_by_game": {"401879301": players},
           # The E0 probe's real board: Arsenal 1.13 / draw 7.0 / Coventry 16.
           "odds_board_by_game": {"401879301": {
               "home_dec": 1.13, "draw_dec": 7.0, "away_dec": 16.0,
               "total_point": 3.5}},
           "publish_min_edge": 0.0}          # floor off unless a test sets it
    ctx.update(kw)
    return ctx


def _by_type(angles):
    return {a.market_type: a for a in angles}


def test_a_striker_gets_the_attacking_props_and_no_keeper_prop():
    angles = build_game_angles(_GAME, _ctx([_striker()]))
    types = _by_type(angles)
    assert "epl_player_saves" not in types          # not his position
    assert any(t.startswith("epl_player_") for t in types)
    # Whatever survived is a real, priced lean with an expectation stamped.
    for a in angles:
        assert 0.03 <= a.model_prob <= 0.97
        assert a.evidence["projected_minutes"] > 0
        assert a.evidence["layers_present"]        # the data ledger stamped


def test_a_keeper_gets_only_the_saves_prop_and_it_prices_off_opponent_sot():
    angles = build_game_angles(_GAME, _ctx([_keeper()]))
    types = _by_type(angles)
    assert set(types) == {"epl_player_saves"}
    saves = types["epl_player_saves"]
    # 5.5 opponent SOT/90 × 0.72 stopped ≈ 4.0, lifted because he's the
    # UNDERDOG keeper (Arsenal 1.13) — the busy-keeper asymmetry.
    assert saves.evidence["expected_saves"] > 3.5
    assert saves.evidence["game_script_factor"] > 1.0
    assert saves.threshold_mode == "over"


def test_a_player_who_will_not_be_on_the_pitch_gets_no_prop_at_all():
    # Ruled out entirely.
    assert build_game_angles(_GAME, _ctx([_striker(availability="out")])) == []
    # A deep-bench cameo player projects under the minutes floor.
    bench = _striker(name="Fringe Player", pid=900, avg_minutes=12.0,
                     start_rate=0.0)
    assert build_game_angles(_GAME, _ctx([bench])) == []


def test_the_goalscorer_prop_is_an_at_least_call_and_reads_the_penalty_role():
    plain = build_game_angles(_GAME, _ctx([_striker()]))
    taker = build_game_angles(
        _GAME, _ctx([_striker(is_penalty_taker=True,
                              team_context={"pen_rate_per90": 0.12})]))
    g_plain = _by_type(plain)["epl_player_goal"]
    g_taker = _by_type(taker)["epl_player_goal"]
    assert g_plain.threshold_mode == "at_least" and g_plain.line == 1.0
    assert "to score" in g_plain.headline
    # Penalties lift the scoring chance and are explained on the card.
    assert g_taker.model_prob > g_plain.model_prob
    assert any("penalties" in r for r in g_taker.reasons)


def test_model_fallback_lines_self_suppress_until_a_real_line_exists():
    """A model-derived O/U line sits at the half-point below our own
    projection, so P(over) is ~50% BY CONSTRUCTION — no edge, correctly
    dropped by the publish floor. Real O/U edges can only come from a MARKET
    line disagreeing with us, which is the honest thing to sell."""
    ctx = _ctx([_striker()], publish_min_edge=0.04)   # the real floor
    types = _by_type(build_game_angles(_GAME, ctx))
    # The unpriced over/under props produce no edge and are not published…
    assert "epl_player_shots_on_target" not in types
    # …while the anytime-goalscorer prop (a fixed 1+ threshold, not a
    # model-chosen line) still carries a genuine read.
    assert types["epl_player_goal"].evidence["line_source"] == "model"


def test_a_market_line_is_preferred_and_creates_a_real_edge():
    ctx = _ctx([_striker()], publish_min_edge=0.04)
    # The book posts SOT at 0.5 — well below what we project for him.
    ctx["consensus"] = {("Erling Haaland", "epl_player_shots_on_target"):
                        {"point": 0.5}}
    sot = _by_type(build_game_angles(_GAME, ctx))[
        "epl_player_shots_on_target"]
    assert sot.line == 0.5 and sot.evidence["line_source"] == "consensus"
    assert sot.side == "YES" and sot.model_prob > 0.6   # a real disagreement
    assert sot.convincing is True


def test_the_publish_floor_drops_filler_and_the_cap_bounds_the_board():
    players = [_striker(name=f"P{i}", pid=i) for i in range(30)]
    ctx = _ctx(players, publish_min_edge=0.0, max_angles_per_game=5)
    assert len(build_game_angles(_GAME, ctx)) == 5
    # A punishing floor drops everything rather than publishing filler.
    ctx2 = _ctx(players, publish_min_edge=0.49)
    assert build_game_angles(_GAME, ctx2) == []


def test_select_keeps_the_best_plus_a_convincing_extra():
    class _A:
        def __init__(self, pid, mt, prob, convincing):
            self.player_id, self.player = pid, f"P{pid}"
            self.market_type, self.model_prob = mt, prob
            self.convincing = convincing
            self.conviction = abs(prob - 0.5)
    cands = [_A(1, "a", 0.62, True), _A(1, "b", 0.58, True),
             _A(1, "c", 0.505, False)]
    kept = {a.market_type for a in _select_leans(cands, min_edge=0.04)}
    assert kept == {"a", "b"}                    # the filler 'c' is dropped


def test_adding_a_NEW_prop_is_one_registry_entry():
    """The upgrade seam: a future idea (e.g. keeper claims per opponent
    cross) needs a spec — not a change to the thesis, niche, or feed."""
    from niches.soccer.prop_specs import (GKP, PropInputs, PropSpec, SPECS,
                                          spec_for)
    before = len(SPECS)
    new = PropSpec(stat="claims",
                   lam_fn=lambda inp: inp.minutes_share * 2.0,
                   env="saves", positions=(GKP,))
    assert new.eligible("GKP") and not new.eligible("FWD")
    assert new.lam_fn(PropInputs(minutes_share=1.0)) == 2.0
    # The registry is a plain tuple + lookup: appending is the whole change.
    assert spec_for("saves").env == "saves"
    assert len(SPECS) == before
