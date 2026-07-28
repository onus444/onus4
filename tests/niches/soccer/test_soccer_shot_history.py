"""Per-player shot history — the last gap in EPL's data.

FPL publishes no shot counts at all, so shots and shots-on-target had nothing
real about the player behind them and (correctly) abstained. ESPN's boxes DO
carry them, and the engine already downloads those boxes for settlement and
for the opponent table. This is the tally that keeps them.

The trap these tests exist to hold shut: shots come from ESPN and minutes come
from FPL. Divide a part-season of shots by a whole season of minutes and every
projection reads low — a silent, systematic bias toward the under.
"""

from niches.soccer.match_harvest import RECORDERS, harvest, load
from niches.soccer.shot_history import (MIN_MATCHES, empty_store,
                                        matches_recorded, players_covered,
                                        record_match, shot_rates)

_ARSENAL = 359


def _game(gid):
    return {"game_id": gid, "home_team": "Arsenal",
            "away_team": "Coventry City", "home_team_id": _ARSENAL,
            "away_team_id": 372}


def _line(pid, sh, sot, played=True):
    return {"player_id": pid, "team_id": _ARSENAL, "sh": sh, "sot": sot,
            "played": played}


def _played(store, pid, sh, sot, matches=MIN_MATCHES):
    for i in range(matches):
        store = record_match(store, _game(f"g{i}"), [_line(pid, sh, sot)])
    return store


# ------------------------------------------------------------ the accumulator

def test_shots_accumulate_across_matches():
    store = _played(empty_store(), 231718, sh=4, sot=2)
    totals, minutes = shot_rates(store, 231718, avg_minutes_per_match=90.0)
    assert totals == {"shots": 12.0, "shots_on_target": 6.0}
    assert minutes == 270.0
    assert matches_recorded(store) == MIN_MATCHES


def test_recording_is_idempotent_by_match_id():
    """The scan re-sees yesterday's finals every few minutes."""
    store = record_match(empty_store(), _game("77"), [_line(1, 3, 1)])
    again = record_match(store, _game("77"), [_line(1, 3, 1)])
    assert matches_recorded(again) == 1
    assert again["players"] == store["players"]


def test_an_unused_substitute_teaches_nothing():
    """His 0 shots are not evidence about his shooting — he never played."""
    store = record_match(empty_store(), _game("1"),
                         [_line(9, 0, 0, played=False)])
    assert store["players"] == {}
    # …and a box we can't read at all leaves the store untouched.
    assert record_match(empty_store(), _game("2"), []) == empty_store()
    assert record_match(empty_store(), {}, [_line(1, 2, 1)]) == empty_store()


# -------------------------------------------------------- the denominator rule

def test_the_minutes_cover_only_the_matches_we_actually_OBSERVED():
    """The bias this prevents. A tally started midway through a season, paired
    with the player's FULL-season minutes, would read as half his true rate.
    The minutes returned are observed-matches × his per-match average."""
    store = _played(empty_store(), 1, sh=4, sot=2, matches=8)
    totals, minutes = shot_rates(store, 1, avg_minutes_per_match=90.0)
    assert minutes == 8 * 90.0                 # NOT a 38-match season
    rate_per_90 = totals["shots"] / minutes * 90.0
    assert rate_per_90 == 4.0                  # exactly what he actually does


def test_a_part_time_player_is_divided_by_his_own_minutes():
    """A substitute who plays 30 minutes a game and takes one shot is a
    3-shots-per-90 player, not a 1-shot-per-90 player."""
    store = _played(empty_store(), 2, sh=1, sot=0, matches=6)
    totals, minutes = shot_rates(store, 2, avg_minutes_per_match=30.0)
    assert round(totals["shots"] / minutes * 90.0, 2) == 3.0


# ------------------------------------------------------------- the floors

def test_a_thin_sample_offers_nothing_rather_than_a_rate():
    """One big night isn't a rate. Below the floor the props keep abstaining
    instead of pricing a fluke."""
    store = _played(empty_store(), 3, sh=6, sot=4, matches=MIN_MATCHES - 1)
    assert shot_rates(store, 3, 90.0) == ({}, None)
    assert players_covered(store) == 0
    # …and the moment the floor is cleared he becomes priceable.
    store = record_match(store, _game("late"), [_line(3, 6, 4)])
    assert shot_rates(store, 3, 90.0)[0]
    assert players_covered(store) == 1


def test_an_unknown_player_or_unusable_minutes_yields_nothing():
    store = _played(empty_store(), 4, sh=3, sot=1)
    assert shot_rates(store, 999, 90.0) == ({}, None)      # never observed
    assert shot_rates(store, 4, None) == ({}, None)        # no minutes to use
    assert shot_rates(store, 4, 0.0) == ({}, None)
    assert shot_rates(None, 4, 90.0) == ({}, None)


def test_a_real_zero_counts_and_a_missing_column_does_not():
    """A striker who took no shots in a match is a fact about him. A box that
    never carried the column is a gap — it must not enter as a zero."""
    store = empty_store()
    for i in range(MIN_MATCHES):
        store = record_match(store, _game(f"z{i}"), [_line(5, 0, 0)])
    assert shot_rates(store, 5, 90.0)[0] == {"shots": 0.0,
                                             "shots_on_target": 0.0}
    # No sh/sot keys at all → he's observed as playing, but no shot sample.
    gapped = empty_store()
    for i in range(MIN_MATCHES):
        gapped = record_match(gapped, _game(f"q{i}"),
                              [{"player_id": 6, "played": True}])
    assert shot_rates(gapped, 6, 90.0) == ({}, None)


# ------------------------------------------------------------- the one fetch

class _Data:
    """ESPN stand-in that counts how many times each box is requested."""

    def __init__(self):
        self.fetches = []

    def box_player_lines(self, game_id):
        self.fetches.append(str(game_id))
        return [_line(231718, 4, 2), {"player_id": 500, "team_id": 372,
                                      "sh": 1, "sot": 0, "played": True}]


def test_both_learners_share_one_download(monkeypatch):
    """The opponent table and the shot tally read the SAME payload, so the
    harvest must fetch each box exactly once and hand it to both."""
    from store.market_memory import MarketMemory
    mem = MarketMemory(":memory:")
    try:
        data = _Data()
        stores = harvest(mem, "epl", data, [_game("1"), _game("2")])
        assert data.fetches == ["1", "2"]          # one fetch per match
        assert set(stores) == set(RECORDERS)
        assert matches_recorded(stores["shot_history"]) == 2
        assert len(stores["team_env"]["seen"]) == 2

        # Both persisted, and a re-harvest of the same finals fetches nothing.
        assert matches_recorded(load(mem, "epl", "shot_history")) == 2
        harvest(mem, "epl", data, [_game("1"), _game("2")])
        assert data.fetches == ["1", "2"]
    finally:
        mem.close()


def test_the_shots_props_switch_on_once_the_tally_is_warm(monkeypatch):
    """The whole point, end to end.

    Before: FPL gives no shot counts, so a shots projection would only be the
    FWD positional average wearing his name — it abstains. After the tally has
    seen him play, he has a rate of his OWN and the props publish."""
    from datetime import timedelta

    from store.market_memory import MarketMemory
    from tests.niches.soccer.test_epl_niche import _NOW, _Espn, _niche

    # Havertz's confirmed ESPN athlete id, per the shared fixtures.
    havertz_espn_id = 231718

    def _types(seed_shots):
        mem = MarketMemory(":memory:")
        try:
            n = _niche(monkeypatch, mem, _Espn(_NOW + timedelta(hours=2)))
            if seed_shots:
                store = _played(empty_store(), havertz_espn_id, sh=5, sot=2,
                                matches=8)
                mem.system.set_system_state("epl_shot_history", store)
            n.due_notifications(_NOW.timestamp())
            return {r["market_type"] for r in
                    mem.output_feed.angles_for_game(401879301)
                    if not r["invalidated"]}
        finally:
            mem.close()

    cold = _types(seed_shots=False)
    assert "epl_player_shots" not in cold
    assert "epl_player_shots_on_target" not in cold

    warm = _types(seed_shots=True)
    assert "epl_player_shots" in warm or \
        "epl_player_shots_on_target" in warm, \
        "a warm shot tally must make at least one shot prop publishable"
