"""The venue-agnostic thesis generator: drive the existing prop models over
standard lines for a game's resolved cast, and frame strong leans as theses.
Players are deliberately extreme so the leans are deterministic (we assert
direction + framing, never exact probabilities)."""

from niches.mlb.game_book import build_game_book
from niches.mlb.models.player_hits import MLBPlayerHitsModel
from niches.mlb.models.player_home_run import MLBPlayerHomeRunModel
from niches.mlb.models.player_total_bases import MLBPlayerTotalBasesModel
from niches.mlb.models.pitcher_strikeouts import MLBPitcherStrikeoutsModel
from niches.mlb.thesis import generate_theses
from store.market_memory import MarketMemory


class _FakeAPI:
    def __init__(self):
        self._ids = {"Ace Kelvin": 1, "Soft Tosser": 2,
                     "Big Slugger": 3, "Punchless Pete": 4}
        self._pitchers = {
            1: {"K9": 14.0, "HR9": 0.8, "IP": 140, "games_started": 20},
            2: {"K9": 5.0, "HR9": 1.5, "IP": 100, "games_started": 20},
        }
        self._batters = {
            3: {"HR": 50, "H": 90, "PA": 300},   # huge power
            4: {"HR": 1, "H": 80, "PA": 400},    # never homers
        }
        self._teams = {10: {"bat_k_pct": 0.225}, 20: {"bat_k_pct": 0.225}}
        self._lineup = {
            "confirmed": True,
            "away": {"pitcher_id": 1, "batting_order": [
                {"player_id": 3, "name": "Big Slugger", "order": 3}]},
            "home": {"pitcher_id": 2, "batting_order": [
                {"player_id": 4, "name": "Punchless Pete", "order": 6}]},
        }

    def get_player_id(self, name):
        return self._ids.get(name)

    def get_pitcher_season_stats(self, pid, season=None):
        return self._pitchers.get(pid)

    def get_batter_season_stats(self, pid, season=None):
        return self._batters.get(pid)

    def get_team_season_stats(self, tid, season=None):
        return self._teams.get(tid)

    def get_game_lineup(self, pk):
        return self._lineup


def _models():
    return {"player_strikeouts": MLBPitcherStrikeoutsModel(),
            "player_home_run": MLBPlayerHomeRunModel(),
            "player_hits": MLBPlayerHitsModel(),
            "player_total_bases": MLBPlayerTotalBasesModel()}


def _theses():
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    game = {"game_id": 99, "away_team": "Aways", "home_team": "Homes",
            "away_id": 10, "home_id": 20, "venue": "Park",
            "game_datetime": "2026-06-21T23:05:00Z",
            "probable_pitcher_away": "Ace Kelvin",
            "probable_pitcher_home": "Soft Tosser"}
    try:
        gb = build_game_book(game, ctx)
        return generate_theses(gb, _models(), ctx)
    finally:
        mem.close()


def _find(theses, market_type, player):
    return next((t for t in theses if t.market_type == market_type
                 and t.player == player), None)


def test_dominant_pitcher_gets_a_back_strikeout_thesis():
    t = _find(_theses(), "player_strikeouts", "Ace Kelvin")
    assert t is not None
    assert t.side == "YES"
    assert t.headline.startswith("BACK")
    assert t.model_prob > t.baseline
    assert t.reasons                      # carries the model's data rationale


def test_finesse_pitcher_gets_a_fade_strikeout_thesis():
    t = _find(_theses(), "player_strikeouts", "Soft Tosser")
    assert t is not None and t.side == "NO"
    assert t.headline.startswith("FADE")


def test_slugger_backed_and_punchless_faded_on_home_runs():
    theses = _theses()
    slugger = _find(theses, "player_home_run", "Big Slugger")
    pete = _find(theses, "player_home_run", "Punchless Pete")
    assert slugger is not None and slugger.side == "YES"
    assert pete is not None and pete.side == "NO"
    # The HR thesis names the opposing starter it was framed against.
    assert slugger.opposing_pitcher == "Soft Tosser"


def test_theses_ranked_by_conviction_desc():
    theses = _theses()
    convictions = [t.conviction for t in theses]
    assert convictions == sorted(convictions, reverse=True)
    assert len(theses) >= 4


def test_reliability_fn_tilts_conviction_by_proven_roi():
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    game = {"game_id": 99, "away_id": 10, "home_id": 20, "venue": "Park",
            "probable_pitcher_away": "Ace Kelvin",
            "probable_pitcher_home": "Soft Tosser"}
    from niches.mlb.game_book import build_game_book
    from niches.mlb.thesis import generate_theses
    try:
        gb = build_game_book(game, ctx)
        base = {t.market_type + t.player: t.conviction
                for t in generate_theses(gb, _models(), ctx)}
        # A profitable, well-sampled ROI for HR theses lifts their conviction; a
        # losing bucket would fade it; everything un-priced stays put.
        def rel(mt, side):
            if mt == "player_home_run":
                return {"bets": 50, "roi": 0.30}
            if mt == "player_hits":
                return {"bets": 50, "roi": -0.30}
            return {"bets": 0, "roi": None}
        tilted = generate_theses(gb, _models(), ctx, reliability_fn=rel)
        for t in tilted:
            key = t.market_type + t.player
            if t.market_type == "player_home_run":
                assert t.conviction > base[key]      # profitable bucket lifted
            elif t.market_type == "player_hits":
                assert t.conviction < base[key]      # losing bucket faded
            else:
                assert t.conviction == base[key]     # un-priced unchanged
    finally:
        mem.close()


def test_enrich_fn_is_applied_before_pricing():
    # The niche injects enrichment; the model must see the enriched meta. We tag
    # each player's meta as it passes through and assert enrichment ran per player.
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    game = {"game_id": 99, "away_id": 10, "home_id": 20, "venue": "Park",
            "probable_pitcher_away": "Ace Kelvin",
            "probable_pitcher_home": "Soft Tosser"}
    seen = []

    def enrich(meta):
        seen.append(meta.get("subject_player_name"))
        return {**meta, "rolling_k9": 12.0}        # an enrichment layer

    try:
        gb = build_game_book(game, ctx)
        theses = generate_theses(gb, _models(), ctx, enrich_fn=enrich)
        assert "Ace Kelvin" in seen                # enrichment ran per player
        assert theses                              # angles still produced
    finally:
        mem.close()


def test_enrich_fn_none_skips_scratched_player():
    # enrich_fn returning None (scratched / not in lineup) yields no angle for
    # that player — the rest of the cast is unaffected.
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    game = {"game_id": 99, "away_id": 10, "home_id": 20, "venue": "Park",
            "probable_pitcher_away": "Ace Kelvin",
            "probable_pitcher_home": "Soft Tosser"}

    def enrich(meta):
        if meta.get("subject_player_name") == "Ace Kelvin":
            return None                            # scratched
        return meta

    try:
        gb = build_game_book(game, ctx)
        theses = generate_theses(gb, _models(), ctx, enrich_fn=enrich)
        assert not _find(theses, "player_strikeouts", "Ace Kelvin")
        assert _find(theses, "player_strikeouts", "Soft Tosser")
    finally:
        mem.close()


def test_to_dict_surfaces_expected_confidence_and_strength():
    # The card-facing dict carries the at-a-glance fields: expected metric, a
    # readable display, confidence %, and a strong/lean strength tag.
    t = _find(_theses(), "player_strikeouts", "Ace Kelvin")
    d = t.to_dict()
    assert d["expected_value"] is not None and d["expected_stat"] == "K"
    assert d["expected_display"].endswith(" K")
    assert d["strength"] in ("strong", "lean")
    assert isinstance(d["confidence_pct"], int)
    assert "expects" in t.summary_line()


def test_learned_baseline_flips_back_fade_direction():
    # The recorded baseline is the learned one, and it decides side: with a high
    # baseline a given model_prob is a FADE; lower the baseline below model_prob
    # and the same angle becomes a BACK.
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    game = {"game_id": 99, "away_id": 10, "home_id": 20, "venue": "Park",
            "probable_pitcher_away": "Ace Kelvin",
            "probable_pitcher_home": "Soft Tosser"}
    try:
        gb = build_game_book(game, ctx)
        hi = generate_theses(gb, _models(), ctx,
                             baselines={"player_home_run": 0.95})
        lo = generate_theses(gb, _models(), ctx,
                             baselines={"player_home_run": 0.01})
        hi_hr = _find(hi, "player_home_run", "Big Slugger")
        lo_hr = _find(lo, "player_home_run", "Big Slugger")
        assert hi_hr is not None and lo_hr is not None
        assert hi_hr.baseline == 0.95 and lo_hr.baseline == 0.01
        # Same slugger, same model prob — only the learned baseline differs, and
        # it decides the lean: FADE under a high typical, BACK under a low one.
        assert hi_hr.side == "NO" and lo_hr.side == "YES"
    finally:
        mem.close()


def test_batting_order_slot_flows_to_card():
    # The slot from the posted lineup rides onto the angle and renders 'bats 3rd'.
    from niches.mlb.thesis import _batting_slot_label
    t = _find(_theses(), "player_home_run", "Big Slugger")  # away order 3
    assert t.batting_order_slot == 3
    assert t.to_dict()["batting_order_display"] == "bats 3rd"
    # Ordinals + the not-posted (None) case.
    assert _batting_slot_label(1) == "bats 1st"
    assert _batting_slot_label(2) == "bats 2nd"
    assert _batting_slot_label(9) == "bats 9th"
    assert _batting_slot_label(None) is None


def test_total_bases_conservative_pa_when_slot_unknown():
    # With no expected_pa (lineup not posted) the TB model uses a conservative
    # 3.9 PA, not 4.1 — so total bases isn't overstated for an unknown slot.
    from niches.mlb.models.player_total_bases import DEFAULT_PA_PER_GAME
    assert DEFAULT_PA_PER_GAME == 3.9


def test_no_thesis_when_models_missing():
    # An empty model registry yields no theses (nothing to drive), no crash.
    mem = MarketMemory(":memory:")
    ctx = {"memory": mem, "mlb_stats_api": _FakeAPI(), "pybaseball_source": None}
    try:
        gb = build_game_book(
            {"game_id": 1, "away_id": 10, "home_id": 20,
             "probable_pitcher_away": "Ace Kelvin",
             "probable_pitcher_home": "Soft Tosser"}, ctx)
        assert generate_theses(gb, {}, ctx) == []
    finally:
        mem.close()


# ------------------------------------------------- market-aware strength (WS-C2)
from niches.mlb.thesis import market_verdict, recommendation_tier


def test_recommendation_tier_demotes_negative_ev_leans():
    # No market price → model conviction governs.
    assert recommendation_tier(True, {}) == "strong"
    assert recommendation_tier(False, {}) == "lean"
    # Priced and +EV (bet_recommended) → strong.
    assert recommendation_tier(
        True, {"market_prob": 0.55, "edge_vs_market": 0.06,
               "bet_recommended": True}) == "strong"
    # Priced but -EV (the player_hits/YES leak): a model-strong lean the market
    # fades is demoted to a lean, never featured as strong.
    assert recommendation_tier(
        True, {"market_prob": 0.70, "edge_vs_market": -0.12,
               "bet_recommended": False}) == "lean"
    # A model-weak angle is always a lean regardless of the market.
    assert recommendation_tier(
        False, {"market_prob": 0.40, "bet_recommended": True}) == "lean"


def test_market_verdict_reads_the_edge_sign():
    assert market_verdict({}) is None
    assert market_verdict({"market_prob": 0.5, "edge_vs_market": 0.03}) == "+EV"
    assert market_verdict({"market_prob": 0.5, "edge_vs_market": -0.03}) == "-EV"
    assert market_verdict({"market_prob": 0.5, "edge_vs_market": 0.0}) == "fair"


def test_to_dict_applies_the_market_gate():
    t = _find(_theses(), "player_strikeouts", "Ace Kelvin")
    # Force a convincing model but a -EV market read; the card must show a lean.
    t.convincing = True
    t.evidence.update({"market_prob": 0.72, "edge_vs_market": -0.10,
                       "bet_recommended": False})
    d = t.to_dict()
    assert d["strength"] == "lean"
    assert d["market_verdict"] == "-EV"
