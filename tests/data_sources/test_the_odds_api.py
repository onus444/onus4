"""The Odds API source, monthly credit budget, and consensus normalizer."""

import types

from data_normalization.normalizers.the_odds_api import (
    TheOddsAPINormalizer, _devig_two_way)
from data_sources.quota import MonthlyCreditBudget, current_period
from data_sources.the_odds_api import TheOddsAPISource


def _cfg(**over):
    base = {"the_odds_api_base": "https://example.test/v4",
            "the_odds_api_key": "KEY", "the_odds_api_regions": "us",
            "the_odds_api_markets": ["h2h", "totals"],
            "the_odds_api_monthly_credit_budget": 480,
            "the_odds_api_cache_seconds": 3600}
    base.update(over)
    return types.SimpleNamespace(**base)


# ----------------------------------------------------------- budget
def test_budget_local_counter_and_reset_key():
    b = MonthlyCreditBudget("src", budget=5)
    assert b.remaining() == 5 and b.can_spend(2)
    b.record(2)
    assert b.used() == 2 and b.remaining() == 3
    # A non-positive budget disables the source entirely.
    assert not MonthlyCreditBudget("src", budget=0).can_spend(1)
    # The period key is the calendar month — a new month is a new key.
    assert current_period() == current_period()


def test_budget_refuses_when_exhausted():
    b = MonthlyCreditBudget("src", budget=3)
    b.record(3)
    assert not b.can_spend(1)
    assert b.remaining() == 0


# ----------------------------------------------------------- source gating
def test_source_no_key_degrades():
    src = TheOddsAPISource(_cfg(the_odds_api_key=""))
    assert not src.has_key
    assert src.fetch({"kind": "odds"})["backend"] == "nokey"
    assert src.normalize(src.fetch({"kind": "odds"})) == []
    assert src.health_check().healthy is False


def test_source_budget_spent_returns_rate_limited():
    src = TheOddsAPISource(_cfg(the_odds_api_monthly_credit_budget=1))
    # Spend the whole month's allowance through the pool that guards it.
    src.pool.record(src.pool.select(1), 1)
    out = src.fetch({"kind": "odds"})
    assert out["backend"] == "rate_limited"
    assert src.normalize(out) == []


def test_event_odds_disabled_by_flag():
    # With the gate off, event-odds spends nothing and returns 'disabled'.
    src = TheOddsAPISource(_cfg(the_odds_api_event_odds_enabled=False))
    out = src.fetch({"kind": "event_odds", "event_id": "g1"})
    assert out["backend"] == "disabled"
    assert src.normalize(out) == []


def test_event_odds_needs_event_id_when_enabled():
    src = TheOddsAPISource(_cfg(the_odds_api_event_odds_enabled=True))
    assert src.fetch({"kind": "event_odds"})["backend"] == "error"


def test_event_odds_budget_spent_returns_rate_limited():
    src = TheOddsAPISource(_cfg(the_odds_api_event_odds_enabled=True,
                                the_odds_api_monthly_credit_budget=1,
                                the_odds_api_player_prop_markets=["batter_home_runs"]))
    src.pool.record(src.pool.select(1), 1)
    out = src.fetch({"kind": "event_odds", "event_id": "g1"})
    assert out["backend"] == "rate_limited"
    assert src.normalize(out) == []


def test_normalize_event_odds_devigs_props():
    src = TheOddsAPISource(_cfg(the_odds_api_event_odds_enabled=True))
    raw = {"backend": "api", "kind": "event_odds", "data": {
        "id": "g1",
        "bookmakers": [
            {"markets": [
                {"key": "batter_home_runs", "outcomes": [
                    {"description": "Aaron Judge", "name": "Yes", "price": 3.0},
                    {"description": "Aaron Judge", "name": "No", "price": 1.4}]},
                {"key": "batter_hits", "outcomes": [
                    {"description": "Mookie Betts", "name": "Over",
                     "price": 2.0, "point": 1.5},
                    {"description": "Mookie Betts", "name": "Under",
                     "price": 1.8, "point": 1.5}]}]},
        ]}}
    recs = src.normalize(raw)
    by_player = {r["player"]: r for r in recs}
    judge = by_player["Aaron Judge"]
    assert judge["market_key"] == "batter_home_runs"
    # De-vig of (Yes 3.0, No 1.4): (1/3)/((1/3)+(1/1.4)) ≈ 0.318
    assert abs(judge["prob"] - 0.318) < 0.01
    betts = by_player["Mookie Betts"]
    assert betts["market_key"] == "batter_hits" and betts["point"] == 1.5
    assert betts["prob"] > 0.4

    # A one-sided quote (No missing) yields no record — never vig-inflated.
    one_sided = {"backend": "api", "kind": "event_odds", "data": {
        "id": "g2", "bookmakers": [{"markets": [
            {"key": "batter_home_runs", "outcomes": [
                {"description": "Solo Quote", "name": "Yes", "price": 2.0}]}]}]}}
    assert src.normalize(one_sided) == []


def test_normalize_event_odds_covers_every_requested_prop_market():
    # The paid plan requests 7 markets; the parser must not silently drop the
    # ones outside the original 3-market whitelist (total bases, stolen bases,
    # walks, H+R+RBI). Generic two-way de-vig covers them all; non-prop keys
    # (h2h) are still ignored.
    src = TheOddsAPISource(_cfg(the_odds_api_event_odds_enabled=True))

    def _ou(key, player, point):
        return {"key": key, "outcomes": [
            {"description": player, "name": "Over", "price": 2.1, "point": point},
            {"description": player, "name": "Under", "price": 1.75,
             "point": point}]}

    raw = {"backend": "api", "kind": "event_odds", "data": {
        "id": "g3", "bookmakers": [{"markets": [
            _ou("batter_total_bases", "Aaron Judge", 1.5),
            _ou("batter_stolen_bases", "Speedy Pete", 0.5),
            _ou("batter_walks", "Patient Pete", 0.5),
            _ou("batter_hits_runs_rbis", "Bo Bichette", 2.5),
            {"key": "h2h", "outcomes": [
                {"name": "Home", "price": 1.8}, {"name": "Away", "price": 2.0}]},
        ]}]}}
    recs = src.normalize(raw)
    keys = {r["market_key"] for r in recs}
    assert keys == {"batter_total_bases", "batter_stolen_bases",
                    "batter_walks", "batter_hits_runs_rbis"}
    for r in recs:
        assert 0.40 < r["prob"] < 0.50          # de-vig of (2.1, 1.75) ≈ 0.454


def test_estimated_cost_is_markets_times_regions():
    src = TheOddsAPISource(_cfg(the_odds_api_markets=["h2h", "totals"],
                                the_odds_api_regions="us"))
    assert src._estimated_cost() == 2


# ----------------------------------------------------------- normalize/consensus
def test_normalize_aggregates_median_consensus():
    src = TheOddsAPISource(_cfg())
    raw = {"backend": "api", "kind": "odds", "data": [{
        "id": "g1", "home_team": "New York Yankees",
        "away_team": "Los Angeles Dodgers", "commence_time": "2026-06-15T18:00Z",
        "bookmakers": [
            {"markets": [
                {"key": "h2h", "outcomes": [
                    {"name": "New York Yankees", "price": 1.5},
                    {"name": "Los Angeles Dodgers", "price": 2.6}]},
                {"key": "totals", "outcomes": [
                    {"name": "Over", "price": 1.9, "point": 8.5},
                    {"name": "Under", "price": 1.9, "point": 8.5}]}]},
            {"markets": [
                {"key": "h2h", "outcomes": [
                    {"name": "New York Yankees", "price": 1.6},
                    {"name": "Los Angeles Dodgers", "price": 2.4}]}]},
        ]}]}
    recs = src.normalize(raw)
    assert len(recs) == 1
    rec = recs[0]
    assert rec["home_team"] == "New York Yankees"
    assert rec["h2h"]["home_dec"] == 1.55      # median of [1.5, 1.6]
    assert rec["totals"]["point"] == 8.5


def test_devig_two_way_sums_to_one():
    p_a, p_b = _devig_two_way(1.5, 2.6)
    assert abs((p_a + p_b) - 1.0) < 1e-9
    assert p_a > p_b                            # shorter price = higher prob
    assert _devig_two_way(None, 2.0) == (None, None)


def test_normalizer_board_devigs_and_reports_empty():
    # A fake source returning one game; the normalizer de-vigs to probabilities.
    fake = types.SimpleNamespace(get=lambda q: [{
        "home_team": "New York Yankees", "away_team": "Los Angeles Dodgers",
        "commence_time": None,
        "h2h": {"home_dec": 1.55, "away_dec": 2.5, "books": 3},
        "totals": {"point": 8.5, "over_dec": 1.9, "under_dec": 1.9, "books": 3}}])
    board = TheOddsAPINormalizer(fake).get_consensus_board()
    assert not board.meta.is_empty and len(board.games) == 1
    g = board.games[0]
    assert g.prob_home is not None and g.prob_home > g.prob_away
    assert abs(g.prob_over - 0.5) < 1e-6 and g.total_point == 8.5

    empty = TheOddsAPINormalizer(None).get_consensus_board()
    assert empty.meta.is_empty and empty.meta.empty_reason == "disabled"


# ------------------------------------------------------- historical (CLV)
def test_historical_event_odds_cost_is_10x():
    src = TheOddsAPISource(_cfg(the_odds_api_regions="us"))
    assert src.historical_event_odds_cost(["batter_total_bases"]) == 10
    assert src.historical_event_odds_cost(
        ["batter_total_bases", "pitcher_strikeouts"]) == 20


def test_historical_fetches_are_budget_gated():
    src = TheOddsAPISource(_cfg(the_odds_api_monthly_credit_budget=5))
    src.pool.record(src.pool.select(1), 5)     # allowance spent
    ev = src.fetch({"kind": "historical_events", "date": "2026-07-02T22:45:00Z"})
    assert ev["backend"] == "rate_limited"
    odds = src.fetch({"kind": "historical_event_odds", "event_id": "e1",
                      "date": "2026-07-02T22:45:00Z",
                      "markets": ["batter_total_bases"]})
    assert odds["backend"] == "rate_limited"
    # Missing params are errors, not spends.
    assert src.fetch({"kind": "historical_events"})["backend"] == "error"
    assert src.fetch({"kind": "historical_event_odds",
                      "date": "x"})["backend"] == "error"


def test_normalize_unwraps_historical_snapshots():
    src = TheOddsAPISource(_cfg())
    # Events snapshot: {timestamp, data: [events]} → flat identity records.
    events = src.normalize({"backend": "api", "kind": "historical_events",
                            "data": {"timestamp": "t", "data": [
                                {"id": "ev1", "home_team": "H", "away_team": "A",
                                 "commence_time": "c"}]}})
    assert events == [{"source": "the_odds_api",
                       "record_type": "historical_event", "event_id": "ev1",
                       "home_team": "H", "away_team": "A",
                       "commence_time": "c"}]
    # Event-odds snapshot: {timestamp, data: {event}} → the same prop records
    # the live event-odds path produces.
    recs = src.normalize({"backend": "api", "kind": "historical_event_odds",
                          "data": {"timestamp": "t", "data": {
                              "id": "ev1", "bookmakers": [{"markets": [
                                  {"key": "batter_total_bases", "outcomes": [
                                      {"description": "Esmerlyn Valdez",
                                       "name": "Over", "price": 2.6,
                                       "point": 1.5},
                                      {"description": "Esmerlyn Valdez",
                                       "name": "Under", "price": 1.5,
                                       "point": 1.5}]}]}]}}})
    assert len(recs) == 1
    assert recs[0]["market_key"] == "batter_total_bases"
    assert recs[0]["point"] == 1.5 and 0.3 < recs[0]["prob"] < 0.42
