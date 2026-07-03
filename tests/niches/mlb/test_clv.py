"""Closing-line grading: yesterday's settled published angles vs the closing
consensus — side-aware CLV, the hard daily credit cap, per-game market scoping,
idempotency, and the track-record aggregate."""

from niches.mlb.clv import grade_closing_lines
from output_feed import publish_game_angles
from store.market_memory import MarketMemory

_DATE = "2026-07-02"


class _Norm:
    """Fake Odds-API normalizer: one known event, closing props on request."""

    def __init__(self, closing_prob=0.28, point=1.5):
        self.events_calls = []
        self.props_calls = []
        self._closing = closing_prob
        self._point = point

    def get_historical_events(self, date_iso):
        self.events_calls.append(date_iso)
        return [{"event_id": "ev1", "home_team": "Washington Nationals",
                 "away_team": "Pittsburgh Pirates",
                 "commence_time": date_iso}]

    def get_player_props_at(self, event_id, date_iso, markets=None):
        self.props_calls.append((event_id, tuple(markets or ())))
        return [{"market_key": "batter_total_bases", "player": "Esmerlyn Valdez",
                 "prob": self._closing, "point": self._point, "books": 6}]


def _card(player="Esmerlyn Valdez", market_type="player_total_bases",
          pk=776500, side="YES", market_prob=0.22):
    return {"game_pk": pk, "player": player, "player_id": 42,
            "market_type": market_type, "side": side, "line": 1.5,
            "threshold_mode": "at_least", "model_prob": 0.31,
            "confidence": 0.6, "market_prob": market_prob,
            "date_ct": _DATE, "expected_value": 2.1,
            "expected_stat": "total bases", "reasons": [],
            "evidence": {"validation_flags": []}}


def _game(pk=776500):
    return {"game_id": pk, "home_team": "Washington Nationals",
            "away_team": "Pittsburgh Pirates",
            "game_datetime": f"{_DATE}T22:45:00Z"}


def _publish_settle(mem, card, actual=3.0, won=True, date_ct=_DATE):
    mem.mlb_thesis.record(card)
    publish_game_angles(mem, _game(card["game_pk"]), [card])
    # Published rows stamp today's date; pin them to the graded date.
    mem._execute("UPDATE output_feed_angles SET date_ct=?", (date_ct,))
    row = [r for r in mem.mlb_thesis.pending_for_game(card["game_pk"])
           if r["player"] == card["player"]][0]
    mem.mlb_thesis.settle(row["id"], won, actual)
    return row["id"]


def test_grades_side_aware_clv_and_is_idempotent():
    mem = MarketMemory(":memory:")
    try:
        # Published YES at event prob 0.22; the close moved to 0.28 — the market
        # came TOWARD our back: clv = +0.06.
        lid = _publish_settle(mem, _card(market_prob=0.22))
        norm = _Norm(closing_prob=0.28)
        assert grade_closing_lines(mem, norm, _DATE) == 1
        row = [r for r in mem.mlb_thesis.settled_training_rows()
               if r["id"] == lid][0]
        graded = mem._conn.execute(
            "SELECT closing_market_prob, clv FROM mlb_thesis_ledger WHERE id=?",
            (lid,)).fetchone()
        assert graded["closing_market_prob"] == 0.28
        assert abs(graded["clv"] - 0.06) < 1e-9
        assert row is not None
        # Only the published market types were requested (credit scoping).
        assert norm.props_calls == [("ev1", ("batter_total_bases",))]
        # Graded rows drop out of the join — a re-run spends nothing.
        assert grade_closing_lines(mem, norm, _DATE) == 0
        assert len(norm.props_calls) == 1
        # And the track record aggregates it.
        clv = mem.mlb_thesis.type_clv()
        assert clv[0]["market_type"] == "player_total_bases"
        assert clv[0]["bets"] == 1 and clv[0]["avg_clv"] == 0.06
        assert clv[0]["beat_close_rate"] == 1.0
    finally:
        mem.close()


def test_no_side_clv_inverts_for_fades():
    mem = MarketMemory(":memory:")
    try:
        # FADED at event prob 0.22 (our NO side = 0.78); close 0.28 → NO side
        # closed at 0.72: the market moved AGAINST our fade, clv = -0.06.
        _publish_settle(mem, _card(side="NO", market_prob=0.22))
        assert grade_closing_lines(mem, _Norm(closing_prob=0.28), _DATE) == 1
        graded = mem._conn.execute(
            "SELECT clv FROM mlb_thesis_ledger WHERE clv IS NOT NULL"
        ).fetchone()
        assert abs(graded["clv"] - (-0.06)) < 1e-9
    finally:
        mem.close()


def test_missing_publish_price_stores_close_without_clv():
    mem = MarketMemory(":memory:")
    try:
        _publish_settle(mem, _card(market_prob=None))
        assert grade_closing_lines(mem, _Norm(closing_prob=0.28), _DATE) == 1
        graded = mem._conn.execute(
            "SELECT closing_market_prob, clv FROM mlb_thesis_ledger "
            "WHERE closing_market_prob IS NOT NULL").fetchone()
        assert graded["closing_market_prob"] == 0.28 and graded["clv"] is None
        assert mem.mlb_thesis.type_clv() == []   # closing prob alone ≠ a CLV bet
    finally:
        mem.close()


def test_different_line_is_a_different_bet():
    mem = MarketMemory(":memory:")
    try:
        _publish_settle(mem, _card())            # our line 1.5
        norm = _Norm(closing_prob=0.5, point=3.5)  # close quoted at 3.5 — skip
        assert grade_closing_lines(mem, norm, _DATE) == 0
    finally:
        mem.close()


def test_daily_credit_cap_stops_spending():
    mem = MarketMemory(":memory:")
    try:
        # Two games pending; each snapshot costs 10x1 market + 1 for events.
        _publish_settle(mem, _card(pk=1))
        c2 = _card(pk=2, player="Other Guy")
        mem.mlb_thesis.record(c2)
        publish_game_angles(mem, _game(2), [c2])
        mem._execute("UPDATE output_feed_angles SET date_ct=?", (_DATE,))
        row = mem.mlb_thesis.pending_for_game(2)[0]
        mem.mlb_thesis.settle(row["id"], True, 3.0)

        norm = _Norm()
        # Cap covers the first game (1 events + 10 props = 11) but not a second
        # 10-credit snapshot.
        graded = grade_closing_lines(mem, norm, _DATE, daily_credit_cap=15)
        assert graded == 1
        assert len(norm.props_calls) == 1
        # The capped game is still pending — tomorrow's pass resumes it.
        assert len(mem.output_feed.angles_needing_clv(_DATE)) >= 1
    finally:
        mem.close()


def test_unmatched_event_skips_cleanly():
    class _NoEvents(_Norm):
        def get_historical_events(self, date_iso):
            return []

    mem = MarketMemory(":memory:")
    try:
        _publish_settle(mem, _card())
        assert grade_closing_lines(mem, _NoEvents(), _DATE) == 0
    finally:
        mem.close()
