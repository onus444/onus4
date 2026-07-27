"""Multi-season priors, recency-weighted.

Two problems solved at once. FPL's bootstrap totals RESET at the season
rollover, so a model reading them opens matchday 1 knowing nothing about
anybody. And a single season is a thin sample for a young player — thin enough
that, under the abstain rule, he doesn't publish at all.

The thing this must NOT do is pool four years flat. A player isn't stable
across four years, so an old season is discounted rather than either trusted
like new evidence or thrown away.
"""

from niches.soccer.player_history import (SEASON_DECAY, season_rows,
                                          seasons_covered, weighted_priors)
from niches.soccer.player_history_store import coverage, priors_for


def _season(name, minutes, *, xg=None, goals=None, xa=None, assists=None,
            saves=None):
    return {"record_type": "player_season", "season": name,
            "minutes": minutes, "xg": xg, "goals": goals, "xa": xa,
            "assists": assists, "saves": saves}


# ---------------------------------------------------------------- the reading

def test_only_completed_seasons_with_minutes_count_newest_first():
    rows = season_rows([
        _season("2023/24", 900, xg=5.0),
        _season("2025/26", 2700, xg=20.0),
        _season("2024/25", 0, xg=0.0),            # never played — no sample
        {"record_type": "player_gw", "minutes": 90},   # not a season row
    ])
    assert [r["season"] for r in rows] == ["2025/26", "2023/24"]


def test_a_recent_season_outweighs_an_old_one():
    """The whole point of weighting. Identical minutes, wildly different
    output — the recent story has to dominate."""
    recent_hot = weighted_priors([_season("2025/26", 1800, xg=18.0),
                                  _season("2024/25", 1800, xg=2.0)])
    recent_cold = weighted_priors([_season("2025/26", 1800, xg=2.0),
                                   _season("2024/25", 1800, xg=18.0)])
    hot = recent_hot["totals"]["goal"] / recent_hot["minutes"]["goal"]
    cold = recent_cold["totals"]["goal"] / recent_cold["minutes"]["goal"]
    assert hot > cold


def test_an_old_season_still_contributes_rather_than_being_discarded():
    """The coverage win: a thin recent sample plus older ones is a REAL
    sample, so a young player becomes honestly priceable instead of silent."""
    one = weighted_priors([_season("2025/26", 600, xg=4.0)])
    three = weighted_priors([_season("2025/26", 600, xg=4.0),
                             _season("2024/25", 1500, xg=9.0),
                             _season("2023/24", 1200, xg=6.0)])
    assert three["minutes"]["goal"] > one["minutes"]["goal"]
    assert three["seasons"] == 3 and seasons_covered(three) == 3


def test_each_season_back_is_discounted_by_the_decay():
    p = weighted_priors([_season("2025/26", 1000, xg=10.0),
                         _season("2024/25", 1000, xg=10.0)])
    assert p["minutes"]["goal"] == round(1000 * (1 + SEASON_DECAY), 2)


# ------------------------------------------------- the missing-stat guard

def test_a_season_that_never_published_xg_is_not_read_as_zero_chances():
    """FPL only began carrying expected goals partway through its history. A
    player cannot score 12 goals while generating exactly 0.00 xG, so that
    contradiction identifies the gap — and his ACTUAL goals stand in, which is
    still a real measurement of him (CLAUDE.md RULE 1: degrade, don't invent)."""
    p = weighted_priors([_season("2019/20", 2700, xg=0.0, goals=12)])
    assert p["totals"]["goal"] == 12.0
    assert p["minutes"]["goal"] == 2700.0


def test_a_genuine_zero_is_still_a_zero():
    """A defender who really did generate no chances is a FACT about him, not
    a gap — he scored none either, so there is no contradiction to detect."""
    p = weighted_priors([_season("2025/26", 2700, xg=0.0, goals=0)])
    assert p["totals"]["goal"] == 0.0
    assert p["minutes"]["goal"] == 2700.0


def test_stats_carry_their_own_minutes_because_seasons_differ():
    """Saves were published for every season; xG wasn't. Pairing each stat
    with the minutes of the seasons that reported it keeps the numerator and
    the denominator over the same games."""
    p = weighted_priors([_season("2025/26", 1000, xg=1.0, saves=40),
                         _season("2018/19", 1000, saves=50)])  # no xg at all
    assert p["minutes"]["goal"] == 1000.0                       # one season
    assert p["minutes"]["saves"] == round(1000 * (1 + SEASON_DECAY), 2)


def test_an_empty_or_broken_history_yields_nothing_rather_than_zeros():
    for rows in ([], None, [{"record_type": "player_gw"}]):
        p = weighted_priors(rows)
        assert p["totals"] == {} and p["minutes"] == {} and p["seasons"] == 0


# ------------------------------------------------------------- the store read

def test_the_store_reports_who_it_has_warmed():
    store = {"355": {"totals": {"goal": 20.0}, "minutes": {"goal": 2700.0},
                     "seasons": 3, "fetched_at": 1.0}}
    assert priors_for(store, 355)["seasons"] == 3
    assert priors_for(store, 999) is None
    assert priors_for(None, 355) is None
    cov = coverage(store, [355, 999])
    assert cov == {"players": 2, "with_history": 1, "rate": 0.5}
    assert coverage({}, [])["rate"] is None


# ------------------------------------------------------------- end to end

def test_the_store_keeps_the_model_sighted_through_the_season_rollover(
        monkeypatch):
    """The failure this whole module exists to prevent.

    On matchday 1 of a new season FPL's bootstrap totals have reset to zero,
    so a squad built from them has no rate for anyone and every prop abstains.
    With the history store warm, last season's real numbers are still there
    and the board survives."""
    from datetime import timedelta

    from store.market_memory import MarketMemory
    from tests.niches.soccer.test_epl_niche import _NOW, _Espn, _Fpl, _niche

    class _RolledOver(_Fpl):
        """The same league, the morning the new season's counters zeroed."""

        def get(self, q):
            rows = super().get(q)
            if q.get("kind") != "bootstrap":
                return rows
            out = []
            for r in rows:
                if r.get("record_type") == "player":
                    r = {**r, "minutes": 0, "starts": 0, "goals": 0,
                         "assists": 0, "xg": 0.0, "xa": 0.0, "saves": 0}
                out.append(r)
            return out

    def _run(fpl, seed_history):
        mem = MarketMemory(":memory:")
        try:
            n = _niche(monkeypatch, mem, _Espn(_NOW + timedelta(hours=2)), fpl)
            if seed_history:
                mem.system.set_system_state("epl_player_history", {
                    "355": {"totals": {"goal": 18.0, "assists": 5.0},
                            "minutes": {"goal": 2700.0, "assists": 2700.0},
                            "seasons": 3, "fetched_at": 9e12}})
            n.due_notifications(_NOW.timestamp())
            return [r for r in mem.output_feed.angles_for_game(401879301)
                    if not r["invalidated"]]
        finally:
            mem.close()

    # Counters reset and no history → the model knows nothing, and says so.
    assert _run(_RolledOver(), seed_history=False) == []
    # Same morning, history warm → he is priced off three real seasons.
    revived = _run(_RolledOver(), seed_history=True)
    assert revived and {r["player"] for r in revived} == {"Kai Havertz"}
