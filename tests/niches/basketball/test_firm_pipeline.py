"""WNBA firm-or-drop pipeline, end to end through the niche:

  1. a market line exists → the angle is CALIBRATED (calibrated_prob + the full
     priced surface: grade, fair/book odds, ev%, simple_call, pick'em tier/call,
     market_prob) and goes final;
  2. NO line → the honest early read (model_prob set, calibrated_prob null,
     preliminary) — a number is always published, never a blank;
  3. a line arriving FIRMS the same angle in place (preliminary→final);
  4. the firm-or-drop deadline: an angle no line ever priced is withheld
     (invalidated), never left "preliminary + null" live at tip.

These are the WNBA behaviours the shared props_core pipeline must produce with
no WNBA fork — the calibrator, grades, odds, and pick'em are the exact modules
MLB uses; only the data + the firm/deadline wiring are basketball's.
"""

from datetime import datetime, timedelta, timezone

import niches.basketball.niche as niche_mod
from core.slate_window import scoreboard_date
from niches.basketball.niche import WNBANiche
from store.market_memory import MarketMemory

# A fixed mid-day-Central instant so a game's tip never straddles Central
# midnight (which would age it out of the slate window and flake the test).
_NOW = datetime(2026, 7, 15, 17, 0, tzinfo=timezone.utc).timestamp()  # noon CDT
_FIXED = datetime.fromtimestamp(_NOW, timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _gamelog(pts=18, reb=7, ast=4, tpm=2, minutes=31, n=8):
    return {"labels": ["MIN", "REB", "AST", "3PT", "PTS"],
            "categories": [{"events": [
                {"eventId": f"e{i}",
                 "stats": [str(minutes), str(reb), str(ast), f"{tpm}-6",
                           str(pts)]} for i in range(n)]}]}


class _ESPN:
    def __init__(self, tip_dt):
        self.tip = tip_dt

    def get(self, q):
        # Date-addressable scoreboard: return the game only for the Central date
        # it belongs to (the niche fetches today + prior-day explicitly), so the
        # today fetch hits and the env/yesterday fetches don't.
        if q.get("kind") != "scoreboard":
            return []
        if str(q.get("date") or "") == scoreboard_date(self.tip.timestamp()):
            return [{"record_type": "game", "game_id": "401900001",
                     "game_datetime": _iso(self.tip), "status": "STATUS_SCHEDULED",
                     "home_team": "Atlanta Dream", "home_team_id": "3",
                     "away_team": "Los Angeles Sparks", "away_team_id": "20"}]
        return []

    def get_team_roster(self, tid, sport=None, league=None):
        pid = "555" if int(tid) == 3 else "999"
        name = "Rhyne Howard" if int(tid) == 3 else "Dearica Hamby"
        return {"athletes": [{"id": pid, "displayName": name,
                              "position": {"abbreviation": "G"}}]}

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        return _gamelog()


class _Consensus:
    """A togglable market line: off → for_player returns None (no quote); on →
    a real two-way quote for every player, so every angle firms."""

    def __init__(self, on=False):
        self.on = on

    def for_player(self, player, market_type):
        if not self.on:
            return None
        return {"prob": 0.58, "point": 14.5, "books": 5,
                "pos_dec": 1.85, "neg_dec": 2.00}


class _Cfg:
    the_odds_api_event_odds_enabled = True
    mlb_marketing_enabled = False


def _niche(monkeypatch, mem, espn, consensus):
    monkeypatch.setattr(niche_mod, "get_source",
                        lambda name: espn if name == "espn_api" else None)
    n = WNBANiche(_Cfg())
    n.memory = mem
    n.normalizers = {}
    monkeypatch.setattr(n, "_prop_consensus", lambda: consensus)
    return n


def _today_ct():
    from core.timefmt import now_utc, to_central
    return to_central(now_utc()).date().isoformat()


def _wnba_rows(mem):
    return mem.output_feed.angles_for_date(_today_ct(), "wnba")


# --------------------------------------------------------------------- (1)
def test_wnba_angle_is_calibrated_when_a_line_exists(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN(_FIXED + timedelta(hours=4))
        n = _niche(monkeypatch, mem, espn, _Consensus(on=True))
        n.due_notifications(_NOW)
        rows = _wnba_rows(mem)
        assert rows
        r = rows[0]
        # The full priced surface the site reads — the SAME fields MLB gets.
        assert r["calibrated_prob"] is not None
        assert r["market_prob"] is not None
        assert r["grade"] in ("prime", "solid", "pass")
        assert r["fair_american"] is not None
        assert r["book_american"] is not None
        assert r["ev_pct_offered"] is not None
        assert r["simple_call"]
        assert r["pickem_tier"] in ("top", "good", "thin", "skip")
        assert r["pickem_call"]
        assert r["recent_hit_rate"]            # market-independent, still present
        assert r["stage"] == "final"           # priced ⇒ the real call
        assert r["sport"] == "wnba"
    finally:
        mem.close()


# --------------------------------------------------------------------- (2)
def test_model_prob_fallback_when_no_line(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN(_FIXED + timedelta(hours=4))
        n = _niche(monkeypatch, mem, espn, _Consensus(on=False))
        n.due_notifications(_NOW)
        rows = _wnba_rows(mem)
        assert rows
        for r in rows:
            assert r["model_prob"] is not None      # a number is always published
            assert r["calibrated_prob"] is None     # honest: not priced yet
            assert r["stage"] == "preliminary"      # early read
            assert not r["invalidated"]             # still live (before deadline)
    finally:
        mem.close()


# --------------------------------------------------------------------- (3)
def test_preliminary_firms_to_final_when_line_arrives(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN(_FIXED + timedelta(hours=4))
        cons = _Consensus(on=False)
        n = _niche(monkeypatch, mem, espn, cons)
        n.due_notifications(_NOW)                 # early read
        before = {r["angle_id"]: r for r in _wnba_rows(mem)}
        assert before and all(r["calibrated_prob"] is None
                              for r in before.values())
        # A line arrives → same angle_ids firm in place.
        cons.on = True
        n.due_notifications(_NOW)
        after = {r["angle_id"]: r for r in _wnba_rows(mem)}
        for aid, r in before.items():
            assert aid in after                          # matured, not duplicated
            assert after[aid]["stage"] == "final"
            assert after[aid]["calibrated_prob"] is not None
    finally:
        mem.close()


# --------------------------------------------------------------------- (4)
def test_firm_or_drop_deadline_withholds_unpriced_angle(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        # Tip 4h out first → preliminary early reads published.
        espn = _ESPN(_FIXED + timedelta(hours=4))
        cons = _Consensus(on=False)                      # a line never comes
        n = _niche(monkeypatch, mem, espn, cons)
        n.due_notifications(_NOW)
        live = [r for r in _wnba_rows(mem) if not r["invalidated"]]
        assert live and all(r["stage"] == "preliminary" for r in live)

        # Now inside the firm deadline (30 min < default 45) with STILL no line →
        # the un-priced early reads are withheld (invalidated), not left live.
        espn.tip = _FIXED + timedelta(minutes=30)
        n.due_notifications(_NOW)
        rows = _wnba_rows(mem)
        assert rows and all(r["invalidated"] for r in rows)
        # The invariant the fix guarantees: nothing "preliminary + null-priced"
        # is left live at the deadline.
        assert not any(r["stage"] == "preliminary"
                       and r["calibrated_prob"] is None
                       and not r["invalidated"] for r in rows)
    finally:
        mem.close()
