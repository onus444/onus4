"""Set-piece roles: FPL publishes the club's designated orders, so the
penalty and dead-ball flags are a direct READ. This is the biggest single
lever on the anytime-goalscorer prop — before it, the engine's penalty λ bump
was wired but never fired."""

from niches.soccer.roles import has_role_data, role_facts


def test_first_choice_penalty_taker_is_flagged():
    r = role_facts({"penalties_order": 1})
    assert r["is_penalty_taker"] is True and r["penalty_share"] == 1.0
    # No dead-ball duty is not invented.
    assert r["is_set_piece_taker"] is False and r["set_piece_share"] == 0.0


def test_backup_takers_earn_partial_credit_not_the_flag():
    second = role_facts({"penalties_order": 2})
    third = role_facts({"penalties_order": 3})
    # They take them when the first choice is off — real, but not the role.
    assert second["is_penalty_taker"] is False
    assert 0 < third["penalty_share"] < second["penalty_share"] < 1.0


def test_set_piece_duty_takes_the_better_of_corners_and_free_kicks():
    corners = role_facts({"corners_and_indirect_freekicks_order": 1})
    frees = role_facts({"direct_freekicks_order": 1})
    both = role_facts({"corners_and_indirect_freekicks_order": 3,
                       "direct_freekicks_order": 1})
    assert corners["is_set_piece_taker"] and frees["is_set_piece_taker"]
    # Either duty puts him over the ball; the better order wins.
    assert both["set_piece_share"] == 1.0


def test_a_player_with_no_duties_gets_no_flags():
    for record in ({}, {"penalties_order": None}, None,
                   {"penalties_order": "not a number"}):
        r = role_facts(record)
        assert r["is_penalty_taker"] is False
        assert r["is_set_piece_taker"] is False


def test_has_role_data_reports_the_layer_honestly():
    # A feed carrying the orders → the layer is present…
    assert has_role_data([{"penalties_order": None},
                          {"direct_freekicks_order": 2}]) is True
    # …a feed that dropped them entirely → honestly absent (not assumed).
    assert has_role_data([{"player": "X"}, {"player": "Y"}]) is False
    assert has_role_data([]) is False


def test_the_penalty_role_lifts_the_goalscorer_probability_end_to_end():
    """The whole point: the flag now reaches the model and moves the number."""
    from niches.soccer.labels import SoccerLabels          # noqa: F401
    from niches.soccer.league import EPL                    # noqa: F401
    from niches.soccer.thesis import build_game_angles
    from tests.niches.soccer.test_soccer_thesis import (_GAME, _ctx,
                                                        _striker)

    plain = _striker()
    taker = {**_striker(), "penalties_order": 1}
    # The squad layer would set these; here we prove the thesis consumes them.
    from niches.soccer.roles import role_facts as rf
    taker.update(rf(taker))

    def _goal(players):
        return next(a for a in build_game_angles(_GAME, _ctx(players))
                    if a.market_type == "epl_player_goal")

    assert _goal([taker]).model_prob > _goal([plain]).model_prob
    assert any("penalties" in r for r in _goal([taker]).reasons)


def test_the_fpl_source_carries_the_published_orders():
    from data_sources.fpl_api import FPLSource
    rows = FPLSource(None).normalize({"kind": "bootstrap", "data": {
        "element_types": [{"id": 4, "singular_name_short": "FWD"}],
        "elements": [{"id": 1, "web_name": "Taker", "team": 1,
                      "element_type": 4, "penalties_order": 1,
                      "direct_freekicks_order": 2,
                      "corners_and_indirect_freekicks_order": None}]}})
    p = rows[0]
    assert p["penalties_order"] == 1
    assert p["direct_freekicks_order"] == 2
    assert p["corners_and_indirect_freekicks_order"] is None
    # …and they flow straight into the role facts.
    assert role_facts(p)["is_penalty_taker"] is True
