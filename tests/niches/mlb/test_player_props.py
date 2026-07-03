"""MLB player props (Phase 2): the self-learning ticker pipeline, batter stats,
the two prop quant models, and the capped event-odds prop consensus.

The throughline is "discover the ticker format once with AI, then parse it
deterministically forever": the learner runs the (faked) LLM at most once per
series and persists a pattern; the interpreter parses every later market for
free; the models price the prop off the batter's real season rate and an
optional bookmaker-consensus anchor.
"""

import types

import pytest

from data_normalization.normalizers.mlb_stats_api import MLBStatsAPINormalizer
from niches.mlb import prop_interpreter
from niches.mlb.discovery import MLBDiscovery
from niches.mlb.labels import (bet_type_label, canonical_subjects,
                               outcome_labels_from_metadata)
from niches.mlb.models.player_hits import MLBPlayerHitsModel
from niches.mlb.models.player_home_run import MLBPlayerHomeRunModel
from niches.mlb.player_knowledge import MLBPlayerKnowledge
from niches.mlb.prop_consensus import MLBPropConsensus
from niches.mlb.prop_learner import MLBPropLearner
from store.market_memory import MarketMemory


def _mem():
    return MarketMemory(":memory:")


# ----------------------------------------------------------- labels
def test_prop_bet_type_labels():
    assert bet_type_label("player_home_run") == "Player Home Run"
    assert bet_type_label("player_hits") == "Player Hits"


def test_prop_outcome_labels_and_subjects():
    hr = {"market_type": "player_home_run", "subject_player_name": "Aaron Judge"}
    labels = outcome_labels_from_metadata(hr)
    assert "Aaron Judge" in labels.yes and "home run" in labels.yes.lower()
    assert canonical_subjects(hr) == ["Aaron Judge"]

    hits = {"market_type": "player_hits", "subject_player_name": "Mookie Betts",
            "threshold": 1.5}
    lh = outcome_labels_from_metadata(hits)
    assert "1.5" in lh.yes and "Mookie Betts" in lh.yes


# ----------------------------------------------------------- ticker pattern repo
def test_ticker_pattern_repo_roundtrip():
    mem = _mem()
    try:
        repo = mem.mlb_ticker_patterns
        assert repo.get("KXMLBHR") is None
        repo.upsert("KXMLBHR", "player_home_run",
                    {"player_field": "subtitle", "player_mode": "verbatim"},
                    sample_ticker="KXMLBHR-26JUN19-JUDGE", sample_title="HR?",
                    confidence=0.95, method="llm")
        rec = repo.get("kxmlbhr")  # case-insensitive key
        assert rec["market_type"] == "player_home_run"
        assert rec["template"]["player_field"] == "subtitle"
    finally:
        mem.close()


# ----------------------------------------------------------- interpreter
def test_interpreter_verbatim_subtitle_player():
    pattern = {"market_type": "player_home_run",
               "template": {"player_field": "subtitle",
                            "player_mode": "verbatim"}}
    market = {"ticker": "KXMLBHR-26JUN19NYYBOS-1", "series_ticker": "KXMLBHR",
              "title": "Will a Yankee homer?", "subtitle": "Aaron Judge"}
    meta = prop_interpreter.interpret(market, pattern)
    assert meta["market_type"] == "player_home_run"
    assert meta["subject_player"] == "Aaron Judge"
    assert meta["matched_by"] == "learned_pattern"


def test_interpreter_hits_line_extraction():
    pattern = {"market_type": "player_hits",
               "template": {"player_field": "subtitle",
                            "player_mode": "verbatim", "line_field": "title"}}
    market = {"ticker": "KXMLBHITS-26JUN19-BETTS", "series_ticker": "KXMLBHITS",
              "title": "Mookie Betts over 1.5 hits", "subtitle": "Mookie Betts"}
    meta = prop_interpreter.interpret(market, pattern)
    assert meta["market_type"] == "player_hits"
    assert meta["subject_player"] == "Mookie Betts"
    assert meta["threshold"] == 1.5


def test_interpreter_abstains_without_pattern_or_player():
    assert prop_interpreter.interpret({"subtitle": "x"}, {}) is None
    pattern = {"market_type": "player_home_run", "template": {}}
    assert prop_interpreter.interpret({"title": "", "subtitle": ""},
                                      pattern) is None


# ----------------------------------------------------------- learner (faked LLM)
class _ToolUse:
    def __init__(self, payload):
        self.type = "tool_use"
        self.input = payload


class _Resp:
    def __init__(self, payload):
        self.content = [_ToolUse(payload)]


class _FakeLLM:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def create(self, *a, **k):
        self.calls += 1
        return _Resp(self.payload), "fake-model"


class _FakeMatcher:
    def __init__(self, payload, enabled=True):
        self.enabled = enabled
        self.config = types.SimpleNamespace(
            llm_match_confidence_threshold=0.85, ai_max_tokens=1000,
            llm_est_cost_per_call_usd=0.01)
        self.llm = _FakeLLM(payload)


def test_learner_learns_once_then_caches():
    mem = _mem()
    try:
        payload = {"is_player_prop": True, "prop_type": "home_run",
                   "player_name": "Aaron Judge", "confidence": 0.95}
        matcher = _FakeMatcher(payload)
        learner = MLBPropLearner(matcher=matcher, memory=mem,
                                 config=matcher.config)
        market = {"ticker": "KXMLBHR-26JUN19NYYBOS-1",
                  "series_ticker": "KXMLBHR", "title": "Will Aaron Judge homer?",
                  "subtitle": "Aaron Judge"}
        meta = learner.learn(market)
        assert meta["market_type"] == "player_home_run"
        assert meta["subject_player"] == "Aaron Judge"
        assert matcher.llm.calls == 1
        # The series pattern persisted, so a SECOND market parses with no LLM.
        again = learner.learn({"ticker": "KXMLBHR-26JUN19NYYBOS-2",
                               "series_ticker": "KXMLBHR",
                               "title": "Will Judge homer?",
                               "subtitle": "Aaron Judge"})
        assert again["market_type"] == "player_home_run"
        assert matcher.llm.calls == 1   # served from the learned pattern
        assert mem.mlb_ticker_patterns.get("KXMLBHR") is not None
    finally:
        mem.close()


def test_learner_caches_negative_verdict():
    mem = _mem()
    try:
        payload = {"is_player_prop": False, "prop_type": "other",
                   "player_name": "", "confidence": 0.9}
        matcher = _FakeMatcher(payload)
        learner = MLBPropLearner(matcher=matcher, memory=mem,
                                 config=matcher.config)
        market = {"ticker": "KXMLBPITCHK-26JUN19-COLE",
                  "series_ticker": "KXMLBPITCHK", "title": "Cole strikeouts",
                  "subtitle": "Gerrit Cole"}
        assert learner.learn(market) is None
        assert learner.learn(market) is None
        assert matcher.llm.calls == 1   # negative cached — never re-LLM'd
    finally:
        mem.close()


def test_learner_disabled_without_ai():
    mem = _mem()
    try:
        matcher = _FakeMatcher({}, enabled=False)
        learner = MLBPropLearner(matcher=matcher, memory=mem,
                                 config=matcher.config)
        assert learner.learn({"ticker": "KXMLBHR-1",
                              "series_ticker": "KXMLBHR"}) is None
        assert matcher.llm.calls == 0
    finally:
        mem.close()


# ----------------------------------------------------------- discovery wiring
def test_discovery_extract_metadata_learns_prop():
    mem = _mem()
    try:
        payload = {"is_player_prop": True, "prop_type": "hits",
                   "player_name": "Mookie Betts", "line": 1.5,
                   "confidence": 0.92}
        matcher = _FakeMatcher(payload)
        disc = MLBDiscovery(matcher=matcher, memory=mem)
        market = {"ticker": "KXMLBHITS-26JUN19LADSF-BETTS",
                  "series_ticker": "KXMLBHITS",
                  "title": "Mookie Betts over 1.5 hits", "subtitle": "Mookie Betts"}
        meta = disc.extract_metadata(market)
        assert meta["market_type"] == "player_hits"
        assert meta["subject_player_name"] == "Mookie Betts"
        assert meta["bet_type"] == "Player Hits"
        assert meta["threshold"] == 1.5
    finally:
        mem.close()


def test_discovery_classify_market_type_for_props():
    disc = MLBDiscovery()
    hr_market = types.SimpleNamespace(
        metadata={"market_type": "player_home_run"}, market_id="X")
    hits_market = types.SimpleNamespace(
        metadata={"market_type": "player_hits"}, market_id="Y")
    from niches.base import MarketType
    assert disc.classify_market_type("KXMLBHR", hr_market) == \
        MarketType.YES_NO_EVENT
    assert disc.classify_market_type("KXMLBHITS", hits_market) == \
        MarketType.OVER_UNDER


# ----------------------------------------------------------- batter knowledge
class _BatAPI:
    def __init__(self):
        self.calls = 0

    def get_player_id(self, name):
        return {"Aaron Judge": 592450}.get(name)

    def get_batter_season_stats(self, pid, season=None):
        self.calls += 1
        if pid == 592450:
            return {"player_id": pid, "season": 2026, "HR": 40, "H": 150,
                    "AB": 500, "PA": 600}
        return None


def test_batter_rates_resolve_and_cache():
    mem = _mem()
    try:
        api = _BatAPI()
        know = MLBPlayerKnowledge(mem.mlb_players, api)
        hr_rate, hit_rate, rid = know.batter_rates("Aaron Judge")
        assert rid == 592450
        assert abs(hr_rate - 40 / 600) < 1e-9
        assert abs(hit_rate - 150 / 600) < 1e-9
        assert api.calls == 1
        # Second call serves the cached batting line — no new network.
        know.batter_rates("Aaron Judge")
        assert api.calls == 1
        row = mem.mlb_players.get_by_name("aaron judge")
        assert row["bat_hr"] == 40 and row["bat_pa"] == 600
    finally:
        mem.close()


# ----------------------------------------------------------- prop models
def _market(mid="KXMLBHR-26JUN19NYYBOS-1"):
    return types.SimpleNamespace(market_id=mid, venue="paper",
                                 yes_bid=None, yes_ask=None)


def _ctx(mem, api, prop_consensus=None):
    return {"memory": mem, "mlb_stats_api": api,
            "normalizers": {"mlb_stats_api": MLBStatsAPINormalizer(api)},
            "mlb_prop_consensus": prop_consensus,
            "mlb_consensus_blend_weight": 0.40,
            "data_sources_consulted": []}


def test_home_run_model_prices_from_rate():
    mem = _mem()
    try:
        api = _BatAPI()
        meta = {"market_type": "player_home_run",
                "subject_player_name": "Aaron Judge"}
        pred = MLBPlayerHomeRunModel().predict(_market(), meta, _ctx(mem, api))
        assert pred is not None
        # 4.1 PA * (40/600) HR/PA ≈ 0.273 expected HR -> P(>=1) ≈ 0.239.
        assert 0.18 < pred.quant_prob < 0.32
        assert pred.features["hr_per_pa"] > 0
    finally:
        mem.close()


def test_home_run_model_abstains_without_rate():
    mem = _mem()
    try:
        api = _BatAPI()
        meta = {"market_type": "player_home_run",
                "subject_player_name": "Unknown Guy"}
        assert MLBPlayerHomeRunModel().predict(_market(), meta,
                                               _ctx(mem, api)) is None
    finally:
        mem.close()


def test_hits_model_over_under():
    mem = _mem()
    try:
        api = _BatAPI()
        meta = {"market_type": "player_hits",
                "subject_player_name": "Aaron Judge", "threshold": 1.5}
        pred = MLBPlayerHitsModel().predict(_market("KXMLBHITS-1"), meta,
                                            _ctx(mem, api))
        assert pred is not None
        assert 0.05 < pred.quant_prob < 0.95
        assert pred.features["threshold"] == 1.5
    finally:
        mem.close()


def test_hits_model_abstains_without_line():
    mem = _mem()
    try:
        api = _BatAPI()
        meta = {"market_type": "player_hits",
                "subject_player_name": "Aaron Judge"}
        assert MLBPlayerHitsModel().predict(_market(), meta,
                                            _ctx(mem, api)) is None
    finally:
        mem.close()


def test_home_run_model_blends_consensus():
    mem = _mem()
    try:
        api = _BatAPI()

        class _Con:
            def for_player(self, player, market_type):
                return {"prob": 0.50, "books": 6}

        meta = {"market_type": "player_home_run",
                "subject_player_name": "Aaron Judge"}
        base = MLBPlayerHomeRunModel().predict(_market(), meta, _ctx(mem, api))
        blended = MLBPlayerHomeRunModel().predict(
            _market(), meta, _ctx(mem, api, prop_consensus=_Con()))
        # Consensus at 0.50 pulls the ~0.24 base estimate upward.
        assert blended.quant_prob > base.quant_prob
        assert blended.features["consensus_prob"] == 0.50
    finally:
        mem.close()


# ----------------------------------------------------------- prop consensus cap
class _PropNormalizer:
    """Fakes the Odds API normalizer: a board of 3 games, each with props."""

    def __init__(self):
        self.prop_calls = []

    def get_consensus_board(self):
        games = [types.SimpleNamespace(event_id=f"g{i}") for i in range(5)]
        return types.SimpleNamespace(games=games)

    def get_player_props(self, event_id, markets=None):
        self.prop_calls.append(event_id)
        if event_id == "g0":
            return [{"market_key": "batter_home_runs", "player": "Aaron Judge",
                     "prob": 0.31, "point": None, "books": 5},
                    {"market_key": "batter_total_bases", "player": "Aaron Judge",
                     "prob": 0.46, "point": 1.5, "books": 5}]
        return []


def test_prop_consensus_caps_event_fetches():
    norm = _PropNormalizer()
    con = MLBPropConsensus(norm, max_games=3)
    hit = con.for_player("Aaron Judge", "player_home_run")
    assert hit["prob"] == 0.31 and hit["books"] == 5
    # Only the first 3 of the 5 board games were fetched (the per-day cap).
    assert norm.prop_calls == ["g0", "g1", "g2"]
    # A player not on the board returns None.
    assert con.for_player("Nobody", "player_home_run") is None


def test_prop_consensus_resolves_total_bases():
    # Total bases now maps to the Odds API's batter_total_bases market, so the
    # TB model gets a real market anchor to blend against.
    con = MLBPropConsensus(_PropNormalizer(), max_games=3)
    rec = con.for_player("Aaron Judge", "player_total_bases")
    assert rec is not None and rec["prob"] == 0.46


def test_prop_consensus_disabled_when_no_cap():
    con = MLBPropConsensus(_PropNormalizer(), max_games=0)
    assert con.for_player("Aaron Judge", "player_home_run") is None


class _TimedNormalizer:
    """A board whose games carry commence times, for the delivery-window filter."""

    def __init__(self):
        import time as _t
        now = _t.time()
        # g_soon starts in 1h (in window), g_far in 10h (out), g_live 30m ago.
        self._games = [
            types.SimpleNamespace(event_id="g_far",
                                  commence_time=_iso(now + 10 * 3600)),
            types.SimpleNamespace(event_id="g_soon",
                                  commence_time=_iso(now + 3600)),
            types.SimpleNamespace(event_id="g_live",
                                  commence_time=_iso(now - 1800)),
        ]
        self.prop_calls = []

    def get_consensus_board(self):
        return types.SimpleNamespace(games=self._games)

    def get_player_props(self, event_id, markets=None):
        self.prop_calls.append(event_id)
        return []


def _iso(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def test_delivery_window_filters_and_orders_by_start():
    norm = _TimedNormalizer()
    con = MLBPropConsensus(norm, max_games=20, window_hours=4.0)
    con.for_player("Nobody", "player_home_run")   # triggers the index build
    # The 10h-out game is skipped; the two in-window games are fetched, soonest
    # (already-live) first — so credits go to games about to start / underway.
    assert norm.prop_calls == ["g_live", "g_soon"]


def test_no_window_keeps_all_games():
    norm = _TimedNormalizer()
    con = MLBPropConsensus(norm, max_games=20)   # window_hours=None
    con.for_player("Nobody", "player_home_run")
    assert set(norm.prop_calls) == {"g_far", "g_soon", "g_live"}
