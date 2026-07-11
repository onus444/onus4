"""Marketing selection: only real/buyable/confident angles qualify, the batch
leans toward bet types the system has proven good at, and it spreads across games
(parlay legs, not one game)."""

from niches.mlb.marketing.selection import (marketing_score,
                                            qualifies, select_marketing_angles)


def _angle(angle_id, pk, mtype="player_strikeouts", conf=0.74, **kw):
    a = {"angle_id": angle_id, "game_pk": pk, "player": f"P{angle_id}",
         "market_type": mtype, "side": "OVER", "line_label": "6+ Ks",
         "confidence": conf, "strength": "strong", "market_verdict": "+EV",
         "grade": "prime", "invalidated": 0}
    a.update(kw)
    return a


_SCORES = {"player_strikeouts": {"score": 0.87},
           "player_total_bases": {"score": 0.40}}


def test_qualifies_filters_unreal_or_weak_angles():
    assert qualifies(_angle(1, 10)) is True
    assert qualifies(_angle(2, 10, invalidated=1)) is False        # dead call
    assert qualifies(_angle(3, 10, conf=0.30)) is False            # too unsure
    assert qualifies(_angle(4, 10, market_verdict="-EV")) is False  # market fades
    assert qualifies({**_angle(5, 10), "side": None}) is False      # malformed


def test_prime_only_is_the_default_shop_window():
    # Default: only prime is marketed; a solid lean is held back, a pass never.
    assert qualifies(_angle(1, 10, grade="prime")) is True
    assert qualifies(_angle(2, 10, grade="solid")) is False
    assert qualifies(_angle(3, 10, grade="pass")) is False
    # With prime_only off, everything but a pass qualifies.
    assert qualifies(_angle(4, 10, grade="solid"), prime_only=False) is True
    assert qualifies(_angle(5, 10, grade="pass"), prime_only=False) is False


def test_prime_angle_outranks_a_bare_one():
    prime = _angle(1, 10, grade="prime")
    plain = _angle(2, 11, grade="solid")
    assert marketing_score(prime, _SCORES) > marketing_score(plain, _SCORES)


def test_stronger_type_outscores_a_weaker_one_at_equal_confidence():
    k = _angle(1, 10, "player_strikeouts")
    tb = _angle(2, 11, "player_total_bases")
    assert marketing_score(k, _SCORES) > marketing_score(tb, _SCORES)


def test_batch_spreads_across_games_with_a_per_game_cap():
    # 5 strikeout angles in ONE game + 1 in another; cap 2 per game.
    same = [_angle(i, 10) for i in range(1, 6)]
    other = [_angle(9, 20)]
    picked = select_marketing_angles(same + other, _SCORES,
                                     batch_size=12, per_game_cap=2)
    by_game = {}
    for p in picked:
        by_game[p["game_pk"]] = by_game.get(p["game_pk"], 0) + 1
    assert by_game[10] == 2                    # capped, not all 5
    assert by_game[20] == 1                    # the other game is represented


def test_per_type_cap_spreads_across_bet_types():
    # 8 home-run angles + 2 strikeout angles, each its own game; type cap 3.
    scores = {"player_home_run": {"score": 0.6},
              "player_strikeouts": {"score": 0.9}}
    hrs = [_angle(i, 10 + i, "player_home_run") for i in range(8)]
    ks = [_angle(100 + i, 50 + i, "player_strikeouts") for i in range(2)]
    picked = select_marketing_angles(hrs + ks, scores, batch_size=12,
                                     per_game_cap=4, per_type_cap=3)
    by_type = {}
    for p in picked:
        by_type[p["market_type"]] = by_type.get(p["market_type"], 0) + 1
    assert by_type["player_home_run"] == 3            # not all 8 HRs
    assert by_type["player_strikeouts"] == 2          # the K angles get in


def test_batch_size_caps_the_total():
    angles = [_angle(i, 10 + i) for i in range(20)]   # each its own game
    picked = select_marketing_angles(angles, _SCORES, batch_size=12,
                                     per_game_cap=4, per_type_cap=None)
    assert len(picked) == 12
