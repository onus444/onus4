"""In-game live-state fingerprint + live re-price (#3)."""

import types

from data_sources.mlb_stats_api import _parse_live_state
from niches.mlb.game_signals import compute_fingerprint, fingerprint_changed
from niches.mlb.live_state import (live_state_fingerprint, live_state_patch)
from niches.mlb.reprice import check_and_queue_repredicts
from store.market_memory import MarketMemory


# ----------------------------------------------------- data-source parse
def _feed(inning=5, pitches=72, pitcher_id=694973, abstract="Live",
          home=2, away=1):
    return {
        "gameData": {"status": {"abstractGameState": abstract,
                                 "detailedState": "In Progress"}},
        "liveData": {
            "linescore": {
                "currentInning": inning, "inningState": "Top", "outs": 1,
                "teams": {"home": {"runs": home}, "away": {"runs": away}},
                "defense": {"pitcher": {"id": pitcher_id}},
            },
            "boxscore": {"teams": {"home": {"players": {
                f"ID{pitcher_id}": {"stats": {"pitching": {
                    "numberOfPitches": pitches}}}}}}},
        },
    }


def test_parse_live_state_extracts_fields():
    state = _parse_live_state(_feed(), 1)
    assert state["is_live"] is True
    assert state["inning"] == 5
    assert state["current_pitcher_id"] == 694973
    assert state["current_pitcher_pitches"] == 72


def test_parse_live_state_pregame_not_live():
    state = _parse_live_state(_feed(abstract="Preview"), 1)
    assert state["is_live"] is False


# ----------------------------------------------------- fingerprint
def test_live_fingerprint_pitch_bucket():
    fp1 = live_state_fingerprint(_parse_live_state(_feed(pitches=72), 1))
    fp2 = live_state_fingerprint(_parse_live_state(_feed(pitches=74), 1))
    # 72 and 74 are in the same 15-pitch bucket — no material change.
    assert fp1 == fp2
    fp3 = live_state_fingerprint(_parse_live_state(_feed(pitches=90), 1))
    assert fp3 != fp1  # crossed a bucket → re-price


def test_live_fingerprint_none_when_not_live():
    assert live_state_fingerprint(_parse_live_state(_feed(abstract="Final"), 1)) \
        is None


def test_live_state_patch_flags_removed_pitcher():
    api = types.SimpleNamespace(
        get_game_live_state=lambda pk: _parse_live_state(
            _feed(pitcher_id=999), pk))
    patch = live_state_patch({"game_id": 1, "matched_game_pk": 1},
                             {"subject_player_id": 694973},
                             {"mlb_stats_api": api})
    assert patch["subject_pitcher_removed"] is True
    assert patch["live_pitch_count"] == 72


# ----------------------------------------------------- game_signals integration
class _LiveAPI:
    def __init__(self):
        self.pitches = 72

    def get_game_lineup(self, pk):
        return None

    def get_game_officials(self, pk):
        return []

    def get_game_live_state(self, pk):
        return _parse_live_state(_feed(pitches=self.pitches), pk)


def test_compute_fingerprint_includes_live_state(config):
    api = _LiveAPI()
    ctx = {"mlb_stats_api": api, "config": config}
    game = {"game_id": 1, "probable_pitcher_home_id": 1,
            "probable_pitcher_away_id": 2}
    meta = {"matched_game_pk": 1}
    fp = compute_fingerprint(game, meta, ctx)
    assert "live_state" in fp


def test_live_reprice_disabled_by_config(config):
    config.mlb_live_reprice_enabled = False
    api = _LiveAPI()
    ctx = {"mlb_stats_api": api, "config": config}
    fp = compute_fingerprint(
        {"game_id": 1, "probable_pitcher_home_id": 1,
         "probable_pitcher_away_id": 2}, {"matched_game_pk": 1}, ctx)
    assert "live_state" not in fp


def test_reprice_fires_on_pitch_count_jump(config):
    mem = MarketMemory(":memory:")
    try:
        api = _LiveAPI()
        ctx = {"mlb_stats_api": api, "config": config}
        slate = types.SimpleNamespace(games=lambda: [
            {"game_id": 1, "probable_pitcher_home_id": 1,
             "probable_pitcher_away_id": 2}])
        followed = [{"market_id": "KXMLBSO-1",
                     "metadata": {"market_type": "player_strikeouts",
                                  "matched_game_pk": 1}}]
        assert check_and_queue_repredicts(mem, slate, followed, ctx, config) == []
        # Same 15-pitch bucket (72 and 74 both floor to bucket 4) — no re-price.
        api.pitches = 74
        assert check_and_queue_repredicts(mem, slate, followed, ctx, config) == []
        # Crossed into a new bucket (95 -> bucket 6) — re-price.
        api.pitches = 95
        assert check_and_queue_repredicts(mem, slate, followed, ctx, config) \
            == ["KXMLBSO-1"]
    finally:
        mem.close()


def test_reprice_reresolves_when_pk_missing(config):
    from niches.mlb.slate import MLBSlate

    mem = MarketMemory(":memory:")
    try:
        api = _LiveAPI()
        ctx = {"mlb_stats_api": api, "config": config}

        class _Slate(MLBSlate):
            def games(self):
                return [{"game_id": 1, "home_id": 10, "away_id": 20,
                         "probable_pitcher_home": "Paul Skenes",
                         "probable_pitcher_home_id": 694973,
                         "probable_pitcher_away_id": 2}]

        slate = _Slate(mlb_api=None)
        # No matched_game_pk persisted, but the pitcher resolves to game 1 — the
        # prop must still be fingerprinted (baseline) rather than silently skipped.
        followed = [{"market_id": "KXMLBSO-9",
                     "metadata": {"market_type": "player_strikeouts",
                                  "subject_player_name": "Paul Skenes"}}]
        # First pass establishes a baseline (no queue), proving it wasn't skipped.
        assert check_and_queue_repredicts(mem, slate, followed, ctx, config) == []
        stored = mem.system.get_system_state("mlb_game_signals") or {}
        assert "1" in stored  # a fingerprint was stored for the re-resolved game
    finally:
        mem.close()
