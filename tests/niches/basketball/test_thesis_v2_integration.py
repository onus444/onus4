"""The v2 factors flow through build_game_angles end-to-end: per-stat opponent
env (rebounds no longer priced off points allowed), blowout minutes haircut
from the odds board, rest factor, returning-teammate deflation, and the
evidence stamps for every factor. Everything degrades neutral when a ctx key
is absent (proved by the older thesis tests, which carry none of them)."""

from niches.basketball.espn_data import BasketballData
from niches.basketball.labels import BasketballLabels
from niches.basketball.league import WNBA
from niches.basketball.stat_env import build_stat_env
from niches.basketball.thesis import build_game_angles

_GAME = {"game_id": "401736001", "home_team_id": 3,
         "home_team": "Atlanta Dream", "away_team_id": 20,
         "away_team": "Los Angeles Sparks"}


def _log(pts, reb=8, ast=3, tpm=1, minutes=32, n=10, ids=None):
    ids = ids or [f"e{i}" for i in range(n)]
    return {"labels": ["MIN", "REB", "AST", "3PT", "PTS"],
            "categories": [{"events": [
                {"eventId": gid,
                 "stats": [str(minutes), str(reb), str(ast), f"{tpm}-5",
                           str(pts)]} for gid in ids]}]}


class _Src:
    """Home: one star. Away: a star + a RETURNING scorer (played g3..g7 but
    missed the team's last two games g8, g9 and isn't on the injury report)."""

    def get_team_roster(self, tid, sport=None, league=None):
        if int(tid) == 3:
            return {"athletes": [{"id": "555", "displayName": "Rhyne Howard",
                                  "position": {"abbreviation": "G"}}]}
        return {"athletes": [
            {"id": "2529130", "displayName": "Nneka Ogwumike",
             "position": {"abbreviation": "F"}},
            {"id": "777", "displayName": "Comeback Star",
             "position": {"abbreviation": "G"}}]}

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        if str(aid) == "777":       # returning: absent from g8/g9
            return _log(19, ids=["g7", "g6", "g5", "g4", "g3"])
        if str(aid) == "2529130":
            return _log(17, ids=["g9", "g8", "g7", "g6", "g5", "g4", "g3"])
        return _log(18, tpm=3)

    def get(self, q):
        return []


def _ctx():
    class _Board:
        home_team, away_team = "Atlanta Dream", "Los Angeles Sparks"
        prob_home, prob_away = 0.88, 0.12          # a projected blowout
        total_point = 172.0                        # a fast game

    stat_env = build_stat_env(
        allowed={"Atlanta Dream": {"pts": 82, "reb": 40, "ast": 20, "fg3m": 8},
                 "Los Angeles Sparks": {"pts": 82, "reb": 28, "ast": 20,
                                        "fg3m": 8},
                 "Other": {"pts": 82, "reb": 34, "ast": 20, "fg3m": 8}},
        games_played={"Atlanta Dream": 15, "Los Angeles Sparks": 15,
                      "Other": 15})
    return {
        "data": BasketballData(_Src(), WNBA),
        "labels": BasketballLabels(WNBA),
        "sport": "wnba",
        "stat_env": stat_env,
        "team_base": {"los angeles sparks": {"pts": 80.0, "reb": 34.0,
                                             "ast": 20.0, "fg3m": 8.0}},
        "player_usage": {"nneka ogwumike": 0.26, "comeback star": 0.22,
                         "rhyne howard": 0.28},
        "odds_board_games": [_Board()],
        "league_avg_total": 160.0,
        "schedule_book": {"los angeles sparks": [("2026-07-14", False),
                                                 ("2026-07-12", False)],
                          "atlanta dream": [("2026-07-11", True)]},
        "today_iso": "2026-07-15",
        "recent_games_by_team": {"los angeles sparks":
                                 ["g9", "g8", "g7", "g6", "g5"]},
        "env": {},
        "injuries_by_team": {},
    }


def test_per_stat_env_blowout_rest_and_returning_all_flow():
    angles = build_game_angles(_GAME, _ctx())
    assert angles
    howard = {a.market_type: a for a in angles if a.player == "Rhyne Howard"}
    reb = howard["wnba_player_rebounds"]
    pts = howard["wnba_player_points"]
    # Howard faces the SPARKS (reb-stingy: 28 allowed vs ~34 league) → her
    # rebounds factor cuts while points stays neutral — per-stat, not shared.
    assert reb.evidence["opponent_factor"] < 0.97
    assert abs(pts.evidence["opponent_factor"] - 1.0) < 0.03
    # The 88% favorite implies a big margin → a real minutes haircut on a
    # 32-minute player, stamped with the margin.
    assert reb.evidence["blowout_minutes_factor"] < 1.0
    assert reb.evidence["projected_minutes"] < reb.evidence["base_minutes"]
    assert reb.evidence["expected_margin"] is not None
    # The hot total nudges pace up; Sparks are on a B2B road trip → rest cuts.
    assert reb.evidence["pace_factor"] > 1.0
    nneka = next(a for a in angles if a.player == "Nneka Ogwumike"
                 and a.market_type == "wnba_player_points")
    assert nneka.evidence["rest_factor"] < 1.0
    # Comeback Star missed the Sparks' last two games and is active today →
    # detected as returning; Nneka's points deflate below neutral.
    assert nneka.evidence["returning_factor"] < 1.0
    assert any("returning teammate" in r for r in nneka.reasons)


def test_attribution_dampeners_trim_only_the_distrusted_factors():
    """The feedback dial: a dampened factor keeps its direction but claims
    half as much, the dampened value is what the evidence shows (the trim is
    never invisible), and untouched factors ride through identical."""
    base = build_game_angles(_GAME, _ctx())
    ctx = _ctx()
    ctx["attribution_dampeners"] = {"pace_factor": 0.5,
                                    "opponent_factor": 0.5}
    damp = build_game_angles(_GAME, ctx)

    def _reb(angles):
        return next(a for a in angles if a.player == "Rhyne Howard"
                    and a.market_type == "wnba_player_rebounds")
    b, d = _reb(base), _reb(damp)
    # pace was >1 (hot total) and opponent <1 (reb-stingy Sparks): both pull
    # halfway toward neutral, exactly the bounded formula.
    assert d.evidence["pace_factor"] == \
        round(1 + 0.5 * (b.evidence["pace_factor"] - 1), 4)
    assert d.evidence["opponent_factor"] == \
        round(1 + 0.5 * (b.evidence["opponent_factor"] - 1), 4)
    assert abs(d.evidence["pace_factor"] - 1) < abs(b.evidence["pace_factor"] - 1)
    # Factors the record hasn't indicted are untouched.
    assert d.evidence["rest_factor"] == b.evidence["rest_factor"]
    assert d.evidence["blowout_minutes_factor"] == \
        b.evidence["blowout_minutes_factor"]
    # And the trimmed reads actually move the published model probability.
    assert d.model_prob != b.model_prob


def test_factors_absent_stay_neutral_and_bounded():
    ctx = _ctx()
    for key in ("stat_env", "team_base", "player_usage", "odds_board_games",
                "schedule_book", "recent_games_by_team"):
        ctx[key] = type(ctx[key])()          # empty of the same shape
    ctx["league_avg_total"] = None
    angles = build_game_angles(_GAME, ctx)
    assert angles
    for a in angles:
        ev = a.evidence
        assert ev["opponent_factor"] == 1.0
        assert ev["blowout_minutes_factor"] == 1.0
        assert ev["pace_factor"] == 1.0 and ev["rest_factor"] == 1.0
        assert ev["returning_factor"] == 1.0
        assert ev["projected_minutes"] == ev["base_minutes"]
