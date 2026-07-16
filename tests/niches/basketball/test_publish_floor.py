"""The publish-conviction floor: a player's best lean only publishes when the
model has a real edge on it (filler is dropped), a convincing lean always
survives, and the per-game cap bounds the board — all tunable via ctx."""

from niches.basketball.thesis import (BasketballAngle, _MIN_EDGE,
                                      _PUBLISH_MIN_EDGE, _select_leans)


def _angle(player, prob, pid=None):
    """A minimal lean at a given model probability (edge = |prob - 0.5|)."""
    edge = abs(prob - 0.5)
    return BasketballAngle(
        game_pk=1, player=player, player_id=pid, player_team="X",
        market_type="wnba_player_points", line=15.5, threshold_mode="over",
        side="YES" if prob >= 0.5 else "NO", headline="h",
        model_prob=prob, baseline=0.5, conviction=round(edge, 4),
        confidence=0.6, convincing=bool(edge >= _MIN_EDGE))


def test_floor_drops_no_edge_filler_but_keeps_real_leans():
    cands = [
        _angle("RealEdge", 0.60, pid=1),      # edge .10 → publishes
        _angle("Filler", 0.515, pid=2),       # edge .015 < floor → dropped
        _angle("JustOver", 0.54, pid=3),      # edge .04 >= floor → publishes
    ]
    players = {a.player for a in
               _select_leans(cands, min_edge=_PUBLISH_MIN_EDGE)}
    assert players == {"RealEdge", "JustOver"}          # filler gone


def test_a_convincing_extra_survives_even_below_the_best():
    # Two leans for the SAME player: the best (edge .10) plus a second
    # convincing one (edge .07) — both publish; a third weak one is dropped.
    cands = [
        _angle("Star", 0.60, pid=9),
        BasketballAngle(game_pk=1, player="Star", player_id=9, player_team="X",
                        market_type="wnba_player_rebounds", line=7.5,
                        threshold_mode="over", side="YES", headline="h",
                        model_prob=0.57, baseline=0.5, conviction=0.07,
                        confidence=0.6, convincing=True),
        BasketballAngle(game_pk=1, player="Star", player_id=9, player_team="X",
                        market_type="wnba_player_assists", line=4.5,
                        threshold_mode="over", side="YES", headline="h",
                        model_prob=0.515, baseline=0.5, conviction=0.015,
                        confidence=0.6, convincing=False),
    ]
    kept = _select_leans(cands, min_edge=_PUBLISH_MIN_EDGE)
    types = {a.market_type for a in kept}
    assert types == {"wnba_player_points", "wnba_player_rebounds"}


def test_per_game_cap_keeps_the_top_by_conviction():
    cands = [_angle(f"P{i}", 0.5 + 0.04 + i * 0.01, pid=i) for i in range(10)]
    kept = _select_leans(cands, min_edge=0.0, max_per_game=3)
    assert len(kept) == 3
    # Highest-conviction three survive, in order.
    assert [a.player for a in kept] == ["P9", "P8", "P7"]


def test_floor_of_zero_reproduces_the_old_whole_cast_rule():
    cands = [_angle(f"P{i}", 0.505, pid=i) for i in range(5)]   # all tiny edge
    assert len(_select_leans(cands, min_edge=0.0, max_per_game=None)) == 5
    assert _select_leans(cands, min_edge=0.035) == []           # all filler
