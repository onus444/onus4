"""The basketball thesis builder: rosters → projected stats → per-player lines
(market first, season-median fallback) → selected leans, with OUT players
blocked, questionable flagged, and the whole-cast selection rule."""

from niches.basketball.espn_data import BasketballData
from niches.basketball.labels import BasketballLabels
from niches.basketball.league import WNBA
from niches.basketball.staging import stage_cards
from niches.basketball.thesis import build_game_angles

_GAME = {"game_id": "401736001", "home_team_id": 3, "home_team":
         "Atlanta Dream", "away_team_id": 20, "away_team":
         "Los Angeles Sparks"}


def _log(pts, reb=8, ast=3, tpm=1, minutes=32, n=8):
    return [{"event_id": f"e{i}", "min": minutes, "pts": pts, "reb": reb,
             "ast": ast, "tpm": tpm} for i in range(n)]


class _Src:
    """Two rosters: a star + a deep-bench player (thin minutes) at home; a
    star + an OUT starter away."""

    def get_team_roster(self, tid, sport=None, league=None):
        if int(tid) == 3:
            return {"athletes": [
                {"id": "555", "displayName": "Rhyne Howard",
                 "position": {"abbreviation": "G"}},
                {"id": "777", "displayName": "Deep Bench",
                 "position": {"abbreviation": "F"}}]}
        return {"athletes": [
            {"id": "2529130", "displayName": "Nneka Ogwumike",
             "position": {"abbreviation": "F"}},
            {"id": "888", "displayName": "Star Guard",
             "position": {"abbreviation": "G"}}]}

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        # Shape rows straight into espn_data's parsed vocabulary via labels.
        logs = {"555": _log(18, tpm=3), "2529130": _log(17),
                "888": _log(20), "777": _log(4, minutes=6)}
        rows = logs.get(str(aid), [])
        return {"labels": ["MIN", "REB", "AST", "3PT", "PTS"],
                "categories": [{"events": [
                    {"eventId": r["event_id"],
                     "stats": [str(r["min"]), str(r["reb"]), str(r["ast"]),
                               f"{r['tpm']}-5", str(r["pts"])]}
                    for r in rows]}]}

    def get(self, q):
        return []


class _Consensus:
    def for_player(self, player, market_type):
        if player == "Rhyne Howard" and market_type == "wnba_player_points":
            return {"prob": 0.52, "point": 16.5, "books": 4,
                    "pos_dec": 1.87, "neg_dec": 1.95}
        return None


def _ctx(**over):
    # The consensus is published under the {sport}_prop_consensus key — the SAME
    # convention MLB and attach_staking read, so the market line reaches the
    # thesis's line resolver (a bare ctx['consensus'] was never read).
    ctx = {"data": BasketballData(_Src(), WNBA),
           "labels": BasketballLabels(WNBA),
           "sport": "wnba",
           "wnba_prop_consensus": _Consensus(),
           "env": {3: {"gp": 5, "pts_for_pg": 84.0, "pts_against_pg": 88.0},
                   20: {"gp": 5, "pts_for_pg": 80.0, "pts_against_pg": 78.0}},
           "injuries_by_team": {20: [{"player": "Star Guard",
                                      "status": "Out",
                                      "description": "knee"}]}}
    ctx.update(over)
    return ctx


def test_builds_angles_with_market_line_first_and_fallback_lines():
    angles = build_game_angles(_GAME, _ctx())
    howard_pts = next(a for a in angles
                      if a.player == "Rhyne Howard"
                      and a.market_type == "wnba_player_points")
    assert howard_pts.line == 16.5                     # the market's own line
    assert howard_pts.evidence["line_source"] == "market"
    # A stat no book quoted falls back to the season-median half-point.
    fallback = next(a for a in angles
                    if a.evidence["line_source"] == "season_median")
    assert float(fallback.line) % 1 == 0.5


def test_out_player_never_gets_an_angle_and_teammates_get_usage_lift():
    angles = build_game_angles(_GAME, _ctx())
    assert not any(a.player == "Star Guard" for a in angles)
    # Usage is PER STAT now: the vacated 20 ppg lifts Nneka's POINTS angle
    # (the score-derived team denominator backs points)...
    nneka_pts = next(a for a in angles if a.player == "Nneka Ogwumike"
                     and a.market_type == "wnba_player_points")
    assert nneka_pts.evidence["usage_factor"] > 1.0
    # ...but never her REBOUNDS — a scorer sitting doesn't hand teammates
    # boards, and without a team rebounds denominator the read stays neutral.
    nneka_reb = next(a for a in angles if a.player == "Nneka Ogwumike"
                     and a.market_type == "wnba_player_rebounds")
    assert nneka_reb.evidence["usage_factor"] == 1.0
    # The home side (nobody out) stays neutral.
    howard = next(a for a in angles if a.player == "Rhyne Howard")
    assert howard.evidence["usage_factor"] == 1.0


def test_thin_minutes_player_is_skipped():
    angles = build_game_angles(_GAME, _ctx())
    assert not any(a.player == "Deep Bench" for a in angles)


def test_every_covered_player_keeps_their_strongest_lean():
    angles = build_game_angles(_GAME, _ctx())
    players = {a.player for a in angles}
    assert {"Rhyne Howard", "Nneka Ogwumike"} <= players
    # Cards are pipeline-shaped: to_dict carries the shared vocabulary.
    card = angles[0].to_dict(BasketballLabels(WNBA))
    for key in ("market_type", "side", "line", "line_label", "strength",
                "confidence", "reasons", "evidence", "headline"):
        assert key in card


def test_firm_gates_final_and_questionable_stays_preliminary():
    ctx = _ctx(injuries_by_team={20: [
        {"player": "Star Guard", "status": "Out"},
        {"player": "Nneka Ogwumike", "status": "Questionable",
         "description": "ankle"}]})
    angles = build_game_angles(_GAME, ctx)
    nneka = next(a for a in angles if a.player == "Nneka Ogwumike")
    assert nneka.availability == "questionable"
    cards = [a.to_dict(BasketballLabels(WNBA)) for a in angles]
    # Simulate a market line having FIRMED every card (calibrated_prob set).
    for c in cards:
        c["calibrated_prob"] = 0.6
    staged = {c["player"]: (stage, pending)
              for c, stage, pending in stage_cards(cards, final=True)}
    # A firmed, active player IS the final call...
    assert staged["Rhyne Howard"][0] == "final"
    # ...but a questionable player stays an honest preliminary, pending the
    # availability report even though it's priced.
    assert staged["Nneka Ogwumike"][0] == "preliminary"
    assert "availability_confirmed" in staged["Nneka Ogwumike"][1]
    # An UN-priced card is an early read pending the market line — never final,
    # regardless of the clock. This is the whole fix: no null-priced "final".
    for c in cards:
        c.pop("calibrated_prob", None)
    assert all(s == "preliminary" and "market_line" in pend
               for _, s, pend in stage_cards(cards, final=True))


def test_prob_adjust_fn_is_applied():
    seen = {}

    def shift(market_type, p):
        seen[market_type] = p
        return min(0.97, p + 0.05)

    base = {a.player + a.market_type: a.model_prob
            for a in build_game_angles(_GAME, _ctx())}
    shifted = {a.player + a.market_type: a.model_prob
               for a in build_game_angles(_GAME, _ctx(prob_adjust_fn=shift))}
    assert seen                                       # the shift ran
    assert any(shifted[k] > base[k] for k in base)
