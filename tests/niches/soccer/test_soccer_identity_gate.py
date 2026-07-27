"""The identity gate, end to end through a real scan.

Unit tests prove the resolver picks the right person. These prove the ENGINE
refuses to publish about anyone it hasn't confirmed — the guarantee behind
CLAUDE.md RULE 1, enforced where it actually matters rather than in a helper
nobody calls.
"""

from datetime import timedelta

from store.market_memory import MarketMemory
from tests.niches.soccer.test_epl_niche import _NOW, _Espn, _niche


def _live(mem):
    return [r for r in mem.output_feed.angles_for_game(401879301)
            if not r["invalidated"]]


def test_a_player_missing_from_the_espn_roster_is_never_published(monkeypatch):
    """The headline guarantee. Coventry's keeper is in FPL but absent from
    ESPN's roster, so we cannot say which real person he is — and an
    unidentified player gets no angle rather than a guessed one."""
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))
        espn.rosters["372"] = []                  # Ben Wilson unresolvable
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())

        players = {r["player"] for r in _live(mem)}
        assert "Ben Wilson" not in players
        assert "Kai Havertz" in players            # the resolved one still runs
        # And the miss is REPORTED, not silent — somebody can go look at him.
        cov = mem.system.get_system_state("epl_identity")
        assert cov["unresolved"] >= 1 and cov["rate"] < 1.0
    finally:
        mem.close()


def test_an_ambiguous_name_is_refused_rather_than_guessed(monkeypatch):
    """ESPN spells him neither way, and two brothers share the surname and the
    initial. A coin flip between two real people is the worst outcome
    available, so we publish about neither.

    (An EXACT full-name hit is NOT ambiguous even with a similar name beside
    it — that case resolves, and should.)"""
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))
        espn.rosters["359"] = [
            {"id": "111111", "displayName": "Kevin Havertz"},
            {"id": "222222", "displayName": "Karl Havertz"}]
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())
        assert "Kai Havertz" not in {r["player"] for r in _live(mem)}
    finally:
        mem.close()


def test_a_dead_roster_feed_fails_CLOSED_and_publishes_nothing(monkeypatch):
    """The direction a safety gate must fail in. If we can't identify anyone,
    we sell nothing — we do not fall back to publishing everyone."""
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))
        espn.rosters = {}
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())
        assert _live(mem) == []
        # The board still renders — the slate isn't lost, only the angles.
        board = mem.system.get_system_state("epl_live_board")
        assert board["games"][0]["home_team"] == "Arsenal"
    finally:
        mem.close()


def test_settlement_joins_on_confirmed_identity_not_on_raw_ids(monkeypatch):
    """The bug this replaced: the ledger holds FPL ids and the box holds ESPN
    ids, so the old lookup could never legitimately match — and on a collision
    would have graded the WRONG player. Here Havertz's FPL id is 355 and his
    ESPN id is 231718; grading must still find him."""
    mem = MarketMemory(":memory:")
    try:
        espn = _Espn(_NOW + timedelta(hours=2))
        n = _niche(monkeypatch, mem, espn)
        n.due_notifications(_NOW.timestamp())    # resolves + stores the map
        assert mem.system.get_system_state("epl_identity_map")["231718"] == 355

        mem.epl_thesis.record({
            "game_pk": 401879301, "player": "Kai Havertz", "player_id": 355,
            "market_type": "epl_player_shots", "side": "YES", "line": 2.5,
            "threshold_mode": "over", "model_prob": 0.6, "confidence": 0.6,
            "expected_value": 3.0, "expected_stat": "shots",
            "calibrated_prob": 0.6})

        espn.status = "STATUS_FULL_TIME"
        espn.box = [{"team": {"id": "359"}, "roster": [
            {"athlete": {"id": "231718", "displayName": "Kai Havertz"},
             "starter": True,
             "stats": [{"name": "appearances", "displayValue": "1"},
                       {"name": "totalShots", "displayValue": "4"}]}]}]
        assert n.settle_due_theses() == 1
        assert not mem.epl_thesis.pending_for_game(401879301)
    finally:
        mem.close()
