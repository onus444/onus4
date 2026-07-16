"""The WNBA niche end-to-end over stubbed ESPN data: scan → angles published
to the feed (preliminary early, final near tip, sport-tagged), board + snapshot
under wnba_* keys, then settlement from the box score → graded ledger →
receipts speaking basketball nouns."""

from datetime import datetime, timedelta, timezone

import niches.basketball.niche as niche_mod
from core.slate_window import scoreboard_date
from niches.basketball.niche import WNBANiche
from store.market_memory import MarketMemory

# A fixed mid-day-Central instant so the game's tip never straddles Central
# midnight (which would age it out of the current-day slate window).
_NOW = datetime(2026, 7, 15, 17, 0, tzinfo=timezone.utc).timestamp()  # noon CDT
_FIXED = datetime.fromtimestamp(_NOW, timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _log(pts, reb=8, ast=3, tpm=1, minutes=32, n=8):
    return {"labels": ["MIN", "REB", "AST", "3PT", "PTS"],
            "categories": [{"events": [
                {"eventId": f"e{i}",
                 "stats": [str(minutes), str(reb), str(ast), f"{tpm}-5",
                           str(pts)]} for i in range(n)]}]}


class _ESPN:
    """A one-game WNBA world: pregame now, final later, with a box score."""

    def __init__(self, tip_dt):
        self.tip = tip_dt
        self.final = False

    def get(self, q):
        if q.get("kind") == "scoreboard":
            # Date-addressable: the game only for the Central day it belongs to
            # (today), so today's fetch hits and the env/prior-day fetches don't.
            if str(q.get("date") or "") == scoreboard_date(self.tip.timestamp()):
                return [{"record_type": "game", "game_id": "401736001",
                         "game_datetime": _iso(self.tip),
                         "status": ("STATUS_FINAL" if self.final
                                    else "STATUS_SCHEDULED"),
                         "home_team": "Atlanta Dream", "home_team_id": "3",
                         "away_team": "Los Angeles Sparks", "away_team_id": "20"}]
            return []
        if q.get("kind") == "injuries":
            return []
        return []

    def get_team_roster(self, tid, sport=None, league=None):
        if int(tid) == 3:
            return {"athletes": [{"id": "555", "displayName": "Rhyne Howard",
                                  "position": {"abbreviation": "G"}}]}
        return {"athletes": [{"id": "2529130",
                              "displayName": "Nneka Ogwumike",
                              "position": {"abbreviation": "F"}}]}

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        return _log(18 if str(aid) == "555" else 17)

    def get_game_summary(self, gid, sport=None, league=None):
        if not self.final:
            return {"header": {"competitions": [
                {"status": {"type": {"name": "STATUS_SCHEDULED"}}}]}}
        return {
            "header": {"competitions": [
                {"status": {"type": {"name": "STATUS_FINAL"}}}]},
            "boxscore": {"players": [
                {"team": {"id": "3"},
                 "statistics": [{
                     "labels": ["MIN", "3PT", "REB", "AST", "PTS"],
                     "athletes": [{"athlete": {"id": "555", "displayName":
                                               "Rhyne Howard"},
                                   "starter": True,
                                   "stats": ["33", "2-6", "5", "4", "21"]}]}]},
                {"team": {"id": "20"},
                 "statistics": [{
                     "labels": ["MIN", "3PT", "REB", "AST", "PTS"],
                     "athletes": [{"athlete": {"id": "2529130", "displayName":
                                               "Nneka Ogwumike"},
                                   "starter": True,
                                   "stats": ["30", "1-3", "9", "2", "12"]}]}]},
            ]},
        }


class _Cfg:
    the_odds_api_event_odds_enabled = True     # consensus is stubbed below
    mlb_marketing_enabled = False              # marketing off for the cycle test


class _Consensus:
    """A market line that arrives partway through the day: None until ``on`` is
    flipped (an early read), then a real quote for every player (firms it)."""

    def __init__(self):
        self.on = False

    def for_player(self, player, market_type):
        if not self.on:
            return None
        return {"prob": 0.6, "point": 15.5, "books": 5,
                "pos_dec": 1.80, "neg_dec": 2.05}


def _niche(monkeypatch, mem, espn, consensus):
    monkeypatch.setattr(niche_mod, "get_source",
                        lambda name: espn if name == "espn_api" else None)
    n = WNBANiche(_Cfg())
    n.memory = mem
    n.normalizers = {}
    monkeypatch.setattr(n, "_prop_consensus", lambda: consensus)
    return n


def test_scan_publishes_preliminary_then_final_then_settles(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN(_FIXED + timedelta(hours=5))
        cons = _Consensus()
        n = _niche(monkeypatch, mem, espn, cons)

        # --- Early scan (tip 5h out, no line yet) → preliminary early reads,
        # sport-tagged, model_prob populated but calibrated_prob still null.
        assert n.due_notifications(_NOW) == []
        rows = mem.output_feed.angles_for_date(_today_ct(), "wnba")
        assert rows and all(r["sport"] == "wnba" for r in rows)
        assert all(r["stage"] == "preliminary" for r in rows)
        assert all(r["model_prob"] is not None
                   and r["calibrated_prob"] is None for r in rows)
        assert {r["market_type"] for r in rows} <= {
            "wnba_player_points", "wnba_player_rebounds",
            "wnba_player_assists", "wnba_player_threes", "wnba_player_pra"}
        # Board + snapshot landed under the wnba keys; MLB's v1 key untouched.
        assert mem.system.get_system_state("wnba_live_board")["games"]
        snap = mem.system.get_system_state("output_feed_v1_wnba")
        assert snap["sport"] == "wnba" and snap["angles"]
        assert mem.system.get_system_state("output_feed_v1") is None

        # --- The market line arrives + tip nears → the SAME angle_ids FIRM in
        # place to final, now carrying calibrated_prob + a ledger row.
        cons.on = True
        espn.tip = _FIXED + timedelta(minutes=30)
        prelim_ids = {r["angle_id"] for r in rows}
        n.due_notifications(_NOW)
        rows = mem.output_feed.angles_for_date(_today_ct(), "wnba")
        # The early reads FIRMED in place (same angle_ids, now final + priced);
        # a fresh line can also surface new leans, but nothing lingers un-priced.
        assert prelim_ids <= {r["angle_id"] for r in rows}
        assert all(r["stage"] == "final" for r in rows)
        assert all(r["calibrated_prob"] is not None for r in rows)
        assert mem.wnba_thesis.pending_game_pks() == [401736001]

        # --- Game finals → settlement + receipts with basketball nouns.
        espn.final = True
        settled = n.settle_due_theses(_NOW)
        assert settled > 0
        results = mem.output_feed.recent_results(sport="wnba")
        assert results
        # Every receipt's actual matches the box score for its stat, and the
        # stat noun speaks basketball.
        box = {"Rhyne Howard": {"points": 21.0, "rebounds": 5.0,
                                "assists": 4.0, "threes": 2.0, "pra": 30.0},
               "Nneka Ogwumike": {"points": 12.0, "rebounds": 9.0,
                                  "assists": 2.0, "threes": 1.0, "pra": 23.0}}
        for r in results:
            noun = r["projected_stat"]
            assert noun in ("points", "rebounds", "assists", "threes",
                            "pts+reb+ast")
            stat = "pra" if noun == "pts+reb+ast" else noun
            assert r["actual"] == box[r["player"]][stat]
        # The ledger is graded — the learning loop has fuel.
        roi_types = {r["market_type"] for r in mem.wnba_thesis.type_winrates()}
        assert any(t.startswith("wnba_") for t in roi_types)
        # And MLB's ledger never heard about any of it.
        assert mem.mlb_thesis.pending_game_pks() == []

        # --- Epoch-2 site surfaces are carried through, additively:
        from output_feed.schema import angle_view
        from niches.basketball.epoch import MODEL_EPOCH
        rows = mem.output_feed.angles_for_date(_today_ct(), "wnba")
        view = angle_view(rows[0])
        # A firmed angle carries its typed evidence, derived drivers, epoch, and
        # a firmed_at stamp; drivers are the {key,label,detail,direction} shape.
        assert view["model_epoch"] == MODEL_EPOCH
        assert view["firmed_at"]
        assert isinstance(view["evidence"], dict)
        assert isinstance(view["drivers"], list)
        assert all({"key", "label", "detail", "direction"} <= d.keys()
                   for d in view["drivers"])
        # Settled receipts carry conviction + epoch for segmentation.
        assert all(r.get("model_epoch") == MODEL_EPOCH for r in results)
        assert all("grade" in r and "pickem_tier" in r for r in results)
    finally:
        mem.close()


def test_registry_builds_the_wnba_niche():
    from niches.registry import build_niches

    class _C:
        enabled_niches = ["wnba"]

    niches = build_niches(_C())
    assert "wnba" in niches
    assert niches["wnba"].name == "wnba"
    assert niches["wnba"].predictions_live is False
    assert niches["wnba"].match_market(object()) is False


def _today_ct():
    from core.timefmt import now_utc, to_central
    return to_central(now_utc()).date().isoformat()
