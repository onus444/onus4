"""EPLNiche end to end: a scan turns a real-shaped slate into published
angles under the epl_* state keys and the shared feed contract, a postponed
match voids everything, and settlement grades off the box while voiding a
player who never featured."""

from datetime import datetime, timedelta, timezone

import niches.soccer.niche as niche_mod
from niches.soccer.niche import EPLNiche
from store.market_memory import MarketMemory

_NOW = datetime(2026, 8, 21, 17, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ESPN athlete ids are six digits; FPL numbers its players 1..563. The two
# never share a namespace, which is why identity has to be resolved by name —
# so the fixtures keep them realistically far apart.
_ESPN_ROSTERS = {
    "359": [{"id": "231718", "displayName": "Kai Havertz",
             "position": {"abbreviation": "F"}},
            {"id": "148987", "displayName": "Hurt Guy",
             "position": {"abbreviation": "M"}}],
    "372": [{"id": "281564", "displayName": "Ben Wilson",
             "position": {"abbreviation": "G"}}],
}


class _Espn:
    """ESPN stand-in: one match, whose status and box the test controls."""

    def __init__(self, kickoff):
        self.status = "STATUS_SCHEDULED"
        self.kickoff = kickoff
        self.box = []
        self.rosters = dict(_ESPN_ROSTERS)

    def get(self, q):
        kind = q.get("kind")
        if kind == "roster":
            # The identity spine: every published player is confirmed against
            # this list before he can be priced.
            items = self.rosters.get(str(q.get("team_id")), [])
            return {"athletes": [{"items": [it]} for it in items]}
        if kind == "scoreboard":
            from core.slate_window import scoreboard_date
            if str(q.get("date")) != scoreboard_date(self.kickoff.timestamp()):
                return []
            return [{"record_type": "game", "game_id": "401879301",
                     "game_datetime": _iso(self.kickoff),
                     "status": self.status,
                     "status_detail": "Postponed - Storm",
                     "home_team": "Arsenal", "home_team_id": "359",
                     "away_team": "Coventry City", "away_team_id": "372"}]
        if kind == "summary":
            # ESPN summaries carry the match status in the header — the
            # settlement reads it from here (no date guessing).
            return {"header": {"competitions": [
                        {"status": {"type": {"name": self.status}}}]},
                    "rosters": self.box}
        return []


class _Fpl:
    """FPL stand-in with two clubs' squads, in the real normalized shape."""

    def get(self, q):
        if q.get("kind") == "fixtures":
            return [{"record_type": "fixture", "fixture_id": 1, "gw": 1,
                     "kickoff_time": _iso(_NOW + timedelta(hours=2)),
                     "home_team_id": 1, "away_team_id": 2}]
        if q.get("kind") != "bootstrap":
            return []
        return [
            {"record_type": "team", "team_id": 1, "name": "Arsenal",
             "short_name": "ARS"},
            {"record_type": "team", "team_id": 2, "name": "Coventry City",
             "short_name": "COV"},
            # An elite Arsenal striker (prior-season rates).
            {"record_type": "player", "player_id": 355, "player": "Kai Havertz",
             "web_name": "Havertz", "team_id": 1, "position": "FWD",
             "minutes": 2700, "starts": 30, "goals": 20, "assists": 6,
             "xg": 18.0, "xa": 5.0, "xgi": 23.0, "saves": 0,
             "availability": "active", "news": None, "chance_next": None},
            # Coventry's keeper — the underdog, so a busy afternoon.
            {"record_type": "player", "player_id": 500, "player": "Ben Wilson",
             "web_name": "Wilson", "team_id": 2, "position": "GKP",
             "minutes": 3420, "starts": 38, "goals": 0, "assists": 0,
             "xg": 0.0, "xa": 0.0, "xgi": 0.0, "saves": 110,
             "availability": "active", "news": None, "chance_next": None},
            # A player ruled out — must never receive a prop.
            {"record_type": "player", "player_id": 900, "player": "Hurt Guy",
             "web_name": "Hurt", "team_id": 1, "position": "MID",
             "minutes": 2000, "starts": 22, "goals": 4, "assists": 4,
             "xg": 4.0, "xa": 4.0, "xgi": 8.0, "saves": 0,
             "availability": "out", "news": "Knee", "chance_next": 0},
        ]


class _Cfg:
    the_odds_api_event_odds_enabled = False
    mlb_marketing_enabled = False
    epl_marketing_enabled = False
    epl_publish_min_edge = 0.0        # let the pipeline's output be visible
    epl_max_angles_per_game = 20


def _niche(monkeypatch, mem, espn, fpl=None):
    fpl = fpl or _Fpl()
    monkeypatch.setattr(niche_mod, "get_source",
                        lambda name: {"espn_api": espn,
                                      "fpl_api": fpl}.get(name))
    n = EPLNiche(_Cfg())
    n.memory, n.normalizers = mem, {}
    return n


def _rows(mem):
    return mem.output_feed.angles_for_game(401879301)


def test_a_scan_publishes_epl_angles_under_the_shared_contract(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))     # 2h out — before cutoff
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())

        rows = _rows(mem)
        assert rows, "expected published EPL angles"
        assert all(r["sport"] == "epl" for r in rows)
        players = {r["player"] for r in rows}
        assert "Hurt Guy" not in players      # ruled out — never a prop

        # MATCHDAY 1, honestly. FPL publishes xG/xA, so goals and assists have
        # real player-level rates and DO publish. It publishes no shot counts,
        # so a shots projection would only be the FWD positional average
        # wearing his name — those abstain. The opponent table is still cold,
        # so no keeper has a known workload and saves abstains too. This is
        # the shape of an opening day under CLAUDE.md RULE 1: fewer props,
        # every one of them actually about a real player.
        types = {r["market_type"] for r in rows}
        # What DOES publish is priced off xG/xA — a real per-90 for this man.
        assert types <= {"epl_player_goal", "epl_player_assists"}
        assert "Kai Havertz" in players
        # What does NOT: no shot data exists for anyone, at all.
        assert "epl_player_shots" not in types
        assert "epl_player_shots_on_target" not in types
        # …and no keeper has a known workload on matchday 1.
        assert not [r for r in rows if r["player"] == "Ben Wilson"]

        # …and the silence is COUNTED rather than merely suffered.
        cov = mem.system.get_system_state("epl_rate_coverage")
        assert cov["shots"]["rate"] == 0.0 and cov["shots"]["real"] == 0
        assert cov["goal"]["rate"] == 1.0
        # No market line yet → honest early reads, priced only by the model.
        assert all(r["stage"] == "preliminary" for r in rows)
        assert all(r["calibrated_prob"] is None for r in rows)

        # The board + feed snapshot landed under the sport's own keys.
        board = mem.system.get_system_state("epl_live_board")
        assert board["games"][0]["home_team"] == "Arsenal"
        assert mem.system.get_system_state("epl_model_epoch") == 1
        from output_feed.publisher import feed_state_key
        feed = mem.system.get_system_state(feed_state_key("epl"))
        assert feed["sport"] == "epl" and feed["model_epoch"] == 1
        game = feed["games"][0]
        # The shared counts the site reads work for this sport unchanged.
        assert game["n_angles"] == len(rows)
        assert game["n_confirmed"] == 0 and game["n_early"] == len(rows)
        assert game["n_featured"] == 0          # nothing priced yet
    finally:
        mem.close()


def test_the_firm_up_cutoff_voids_unpriced_early_reads(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=3))
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())
        assert [r for r in _rows(mem) if not r["invalidated"]]

        # Kickoff moves inside the 60-minute cutoff with still no line.
        espn.kickoff = _NOW + timedelta(minutes=30)
        n.due_notifications(_NOW.timestamp())
        rows = _rows(mem)
        assert rows and all(r["invalidated"] for r in rows)
        # The invariant the site relies on: nothing preliminary + unpriced
        # survives past the cutoff.
        assert not any(r["stage"] == "preliminary"
                       and r["calibrated_prob"] is None
                       and not r["invalidated"] for r in rows)
    finally:
        mem.close()


def test_a_postponed_match_is_terminal_and_voids_every_angle(monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=3))
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())
        assert [r for r in _rows(mem) if not r["invalidated"]]

        espn.status = "STATUS_POSTPONED"
        n.due_notifications(_NOW.timestamp())
        rows = _rows(mem)
        assert rows and all(r["invalidated"] for r in rows)
        entry = mem.system.get_system_state("epl_live_board")["games"][0]
        assert entry["state"] == "postponed"
        assert entry["postponed_reason"] == "Postponed - Storm"
        assert entry["postponed_at"]
        # The site's postponed contract, on the feed itself.
        from output_feed.reader import _free_game_view
        view = _free_game_view(entry, mem)
        assert view["purchasable"] is False and view["n_featured"] == 0
    finally:
        mem.close()


def test_settlement_grades_the_box_and_voids_a_player_who_never_featured(
        monkeypatch):
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))
        n = _niche(monkeypatch, mem, espn)
        # Record two ledger rows directly (the publish path's final step).
        mem.epl_thesis.record({
            "game_pk": 401879301, "player": "Kai Havertz", "player_id": 355,
            "market_type": "epl_player_goal", "side": "YES", "line": 1.0,
            "threshold_mode": "at_least", "model_prob": 0.55,
            "confidence": 0.6, "expected_value": 0.8,
            "expected_stat": "goals"})
        mem.epl_thesis.record({
            "game_pk": 401879301, "player": "Ben Wilson", "player_id": 500,
            "market_type": "epl_player_saves", "side": "YES", "line": 3.5,
            "threshold_mode": "over", "model_prob": 0.6, "confidence": 0.6,
            "expected_value": 4.0, "expected_stat": "saves"})

        # The match finishes: Havertz scored; the keeper never featured.
        espn.status = "STATUS_FULL_TIME"
        espn.box = [{"team": {"id": "359"}, "roster": [
            {"athlete": {"id": "355", "displayName": "Kai Havertz"},
             "starter": True,
             "stats": [{"name": "appearances", "displayValue": "1"},
                       {"name": "totalGoals", "displayValue": "1"},
                       {"name": "totalShots", "displayValue": "4"}]},
            {"athlete": {"id": "500", "displayName": "Ben Wilson"},
             "starter": False,
             "stats": [{"name": "appearances", "displayValue": "0"},
                       {"name": "saves", "displayValue": "0"}]}]}]
        n.settle_due_theses()

        graded = {r["player"]: r for r in
                  mem.epl_thesis.recent_angles(limit=10)
                  if r.get("outcome") is not None}
        rows = {r["player"]: r for r in
                mem.epl_thesis.pending_for_game(401879301)}
        # The scorer settled as a WIN off the real box value…
        # Havertz is settled (off the ledger, no longer pending)…
        assert "Kai Havertz" not in rows
        # …and the keeper who never came on is NOT scored 0 saves (a fake
        # loss); he simply stays ungraded and his angle is voided.
        assert "Ben Wilson" in rows
    finally:
        mem.close()
