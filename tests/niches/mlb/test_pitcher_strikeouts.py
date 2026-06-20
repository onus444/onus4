"""Pitcher-strikeout prop model + slate + prop-game resolution (player-props
refactor). Verifies the Poisson over-prob from a pitcher's K/9 and workload, the
opponent-lineup factor, slate game-state gating, and player->game association.
"""

import types

from niches.mlb.matchup import build_matchup_patch
from niches.mlb.models.pitcher_strikeouts import MLBPitcherStrikeoutsModel
from niches.mlb.prop_game import resolve_prop_game
from niches.mlb.slate import LIVE, PREGAME, SCHEDULED, MLBSlate
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


class _PitchAPI:
    """A fake Stats API exposing just what the strikeout path needs."""

    def __init__(self):
        self.calls = 0

    def get_player_id(self, name):
        return 694973 if "skenes" in (name or "").lower() else None

    def get_pitcher_season_stats(self, pid, season=None):
        self.calls += 1
        if pid == 694973:
            # ~11.5 K/9 over ~6 IP per start.
            return {"player_id": pid, "season": 2026, "K9": 11.5, "IP": 90.0,
                    "games_started": 15, "HR9": 0.8}
        return None

    def get_team_season_stats(self, team_id, season=None):
        # The opposing lineup whiffs a lot (above the 0.225 league baseline).
        return {"team_id": team_id, "bat_k_pct": 0.27}


def _market(mid="KXMLBSO-26JUN20-SKENES"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


def _ctx(mem, api):
    return {"memory": mem, "mlb_stats_api": api, "normalizers": {},
            "data_sources_consulted": []}


def test_strikeout_model_prices_over_from_k9():
    mem = _mem()
    try:
        api = _PitchAPI()
        meta = {"market_type": "player_strikeouts",
                "subject_player_name": "Paul Skenes", "threshold": 5.5}
        pred = MLBPitcherStrikeoutsModel().predict(_market(), meta, _ctx(mem, api))
        assert pred is not None
        # 11.5 K/9 * (6 IP / 9) = ~7.67 expected K -> P(>5.5) is a strong over.
        assert pred.quant_prob > 0.6
        assert pred.features["pitcher_k9"] == 11.5
        assert 5.5 < pred.features["expected_strikeouts"] < 9.0
    finally:
        mem.close()


def test_strikeout_model_abstains_without_line_or_rate():
    mem = _mem()
    try:
        api = _PitchAPI()
        no_line = {"market_type": "player_strikeouts",
                   "subject_player_name": "Paul Skenes"}
        unknown = {"market_type": "player_strikeouts",
                   "subject_player_name": "Nobody", "threshold": 5.5}
        model = MLBPitcherStrikeoutsModel()
        assert model.predict(_market(), no_line, _ctx(mem, api)) is None
        assert model.predict(_market(), unknown, _ctx(mem, api)) is None
    finally:
        mem.close()


def test_opponent_factor_lifts_a_high_strikeout_lineup():
    mem = _mem()
    try:
        api = _PitchAPI()
        base = {"market_type": "player_strikeouts",
                "subject_player_name": "Paul Skenes", "threshold": 6.5}
        with_opp = {**base, "opp_team_k_pct": 0.27}
        model = MLBPitcherStrikeoutsModel()
        p_base = model.predict(_market(), base, _ctx(mem, api)).quant_prob
        p_opp = model.predict(_market(), with_opp, _ctx(mem, api)).quant_prob
        assert p_opp > p_base  # a whiff-prone lineup raises the over
    finally:
        mem.close()


# ------------------------------------------------------------------- slate
def _game(dt, status="Scheduled", **kw):
    g = {"game_id": 1, "game_datetime": dt, "status": status,
         "home_id": 10, "away_id": 20, "home_team": "Pirates",
         "away_team": "Cubs", "venue": "PNC Park",
         "probable_pitcher_home": "Paul Skenes",
         "probable_pitcher_home_id": 694973,
         "probable_pitcher_away": "Jameson Taillon",
         "probable_pitcher_away_id": 592836}
    g.update(kw)
    return g


def test_slate_game_state_buckets():
    now = 1_000_000.0
    slate = MLBSlate(mlb_api=None, now_fn=lambda: now, pregame_hours=3.0)
    far = _game(_iso(now + 6 * 3600))
    soon = _game(_iso(now + 1 * 3600))
    started = _game(_iso(now - 600))
    final = _game(_iso(now - 3 * 3600), status="Final")
    assert slate.game_state(far) == SCHEDULED
    assert slate.game_state(soon) == PREGAME
    assert slate.game_state(started) == LIVE
    assert slate.game_state(final) == "final"


def test_prop_game_resolves_pitcher_to_opponent_and_venue():
    now = 1_000_000.0
    game = _game(_iso(now + 3600))

    class _Slate(MLBSlate):
        def games(self):
            return [game]

    slate = _Slate(mlb_api=None, now_fn=lambda: now)
    meta = {"market_type": "player_strikeouts",
            "subject_player_name": "Paul Skenes"}
    found, patch = resolve_prop_game(meta, slate, {})
    assert found is game
    assert patch["is_home"] is True
    assert patch["opponent_team_id"] == 20          # away (Cubs)
    assert patch["opponent_team_name"] == "Cubs"
    assert patch["resolved_venue"] == "PNC Park"


def test_matchup_patch_adds_opponent_team_k_for_pitcher_prop():
    mem = _mem()
    try:
        api = _PitchAPI()
        meta = {"market_type": "player_strikeouts",
                "subject_player_name": "Paul Skenes", "opponent_team_id": 20}
        patch = build_matchup_patch(meta, _ctx(mem, api))
        assert patch["opp_team_k_pct"] == 0.27
    finally:
        mem.close()


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
