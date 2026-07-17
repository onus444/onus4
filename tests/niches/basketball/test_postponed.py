"""A postponed WNBA game is detected from the ESPN status (the schedule feed we
already fetch — no news scraping), never sold: no new angles are built, any
already-published angles are invalidated, and the board marks it postponed."""

from datetime import datetime, timedelta, timezone

import niches.basketball.niche as niche_mod
from core.slate_window import scoreboard_date
from niches.basketball.niche import WNBANiche
from store.market_memory import MarketMemory

_NOW = datetime(2026, 7, 16, 17, 0, tzinfo=timezone.utc).timestamp()
_FIXED = datetime.fromtimestamp(_NOW, timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _gamelog(n=8):
    return {"labels": ["MIN", "REB", "AST", "3PT", "PTS"],
            "categories": [{"events": [
                {"eventId": f"e{i}",
                 "stats": ["31", "7", "4", "2-5", "18"]} for i in range(n)]}]}


class _ESPN:
    """One game whose status the test flips to postponed. Tip is tonight."""

    def __init__(self):
        self.status = "STATUS_SCHEDULED"
        self.tip = _FIXED + timedelta(hours=3)

    def get(self, q):
        if q.get("kind") != "scoreboard":
            return []
        if str(q.get("date") or "") == scoreboard_date(self.tip.timestamp()):
            return [{"record_type": "game", "game_id": "401900500",
                     "game_datetime": _iso(self.tip), "status": self.status,
                     "home_team": "Dallas Wings", "home_team_id": "3",
                     "away_team": "New York Liberty", "away_team_id": "20"}]
        return []

    def get_team_roster(self, tid, sport=None, league=None):
        pid = "555" if int(tid) == 3 else "999"
        name = "Arike Ogunbowale" if int(tid) == 3 else "Sabrina Ionescu"
        return {"athletes": [{"id": pid, "displayName": name,
                              "position": {"abbreviation": "G"}}]}

    def get_athlete_gamelog(self, aid, sport=None, league=None):
        return _gamelog()


class _Cfg:
    the_odds_api_event_odds_enabled = False
    mlb_marketing_enabled = False


def _niche(monkeypatch, mem, espn):
    monkeypatch.setattr(niche_mod, "get_source",
                        lambda name: espn if name == "espn_api" else None)
    n = WNBANiche(_Cfg())
    n.memory = mem
    n.normalizers = {}
    return n


def _today_ct():
    from core.timefmt import now_utc, to_central
    return to_central(now_utc()).date().isoformat()


def test_postponed_game_pulls_angles_and_marks_the_board(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN()
        n = _niche(monkeypatch, mem, espn)

        # --- Scheduled: the game publishes early-read angles as normal.
        n.due_notifications(_NOW)
        live = [r for r in mem.output_feed.angles_for_date(_today_ct(), "wnba")
                if not r["invalidated"]]
        assert live, "expected early-read angles before the postponement"

        # --- ESPN flips the game to postponed → next scan pulls it.
        espn.status = "STATUS_POSTPONED"
        n.due_notifications(_NOW)

        rows = mem.output_feed.angles_for_date(_today_ct(), "wnba")
        assert rows and all(r["invalidated"] for r in rows)   # every angle pulled
        assert all(r["invalidated_reason"] and "postpon" in
                   r["invalidated_reason"].lower() for r in rows)

        board = mem.system.get_system_state("wnba_live_board")
        entry = next(g for g in board["games"] if g["game_pk"] == 401900500)
        assert entry["state"] == "postponed"
        assert entry["theses_status"] == "postponed"

        # The site's game view renders it non-purchasable (no live angles).
        from output_feed.reader import _free_game_view
        view = _free_game_view(entry, mem)
        assert view["state"] == "postponed" and view["purchasable"] is False
    finally:
        mem.close()


def test_game_state_classifies_the_postponed_statuses():
    for status in ("STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_CANCELLED",
                   "STATUS_SUSPENDED"):
        assert WNBANiche._game_state({"status": status}) == "postponed"
    assert WNBANiche._game_state({"status": "STATUS_SCHEDULED"}) == "pregame"
    assert WNBANiche._game_state({"status": "STATUS_FINAL"}) == "final"


def test_postponed_reason_keeps_a_phrase_but_drops_the_bare_word():
    # A real ESPN detail ("Postponed - Weather") is a human phrase → kept.
    assert (WNBANiche._postponed_reason({"status_detail": "Postponed - Weather"})
            == "Postponed - Weather")
    # …but the bare state word carries nothing the site doesn't know from
    # `state`, so it's dropped (site uses its own copy).
    for bare in ("Postponed", "postponed", "Canceled", "Suspended", "PPD", ""):
        assert WNBANiche._postponed_reason({"status_detail": bare}) is None
    assert WNBANiche._postponed_reason({}) is None


def test_postponed_reason_and_at_reach_the_game_view(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _ESPN()
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW)                      # early-read angles first

        # ESPN reports the game postponed *with a human reason* (the detail the
        # scoreboard normalizer surfaces as status_detail).
        espn.status = "STATUS_POSTPONED"
        espn.get = _with_detail(espn, "Postponed - Weather")
        n.due_notifications(_NOW)

        board = mem.system.get_system_state("wnba_live_board")
        entry = next(g for g in board["games"] if g["game_pk"] == 401900500)
        assert entry["postponed_reason"] == "Postponed - Weather"
        first_seen = entry["postponed_at"]
        assert first_seen and first_seen.endswith("+00:00")

        from output_feed.reader import _free_game_view
        view = _free_game_view(entry, mem)
        assert view["postponed_reason"] == "Postponed - Weather"
        assert view["postponed_at"] == first_seen
        assert view["state"] == "postponed" and view["purchasable"] is False

        # A later scan (10 min on) must NOT jitter the first-seen timestamp.
        later = _NOW + 600
        n.due_notifications(later)
        board2 = mem.system.get_system_state("wnba_live_board")
        entry2 = next(g for g in board2["games"] if g["game_pk"] == 401900500)
        assert entry2["postponed_at"] == first_seen   # stable across scans
    finally:
        mem.close()


def _with_detail(espn, detail):
    """Wrap the stub's scoreboard so its game record carries a status_detail
    (what the real scoreboard normalizer would attach from ESPN)."""
    inner = _ESPN.get

    def get(q):
        rows = inner(espn, q)
        for r in rows:
            r["status_detail"] = detail
        return rows
    return get
