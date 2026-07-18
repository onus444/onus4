"""output_feed staging: the earlier-publish lifecycle. A lineup-independent
pitcher angle publishes EARLY as preliminary, matures IN PLACE to final under the
same angle_id when lineups confirm, and can be invalidated for buyer protection —
all additive to the frozen v1 contract (old rows read back as plain final)."""

from output_feed import (build_feed, invalidate_game_angles,
                         publish_game_angles)
from output_feed.schema import angle_view
from store.market_memory import MarketMemory


def _k(game_pk=555, market_verdict="+EV"):
    return {"game_pk": game_pk, "player": "Ace Starter", "player_id": 7,
            "player_team": "TOR", "market_type": "player_strikeouts",
            "line": 6.5, "threshold_mode": "at_least", "side": "OVER",
            "headline": "OVER — Ace misses bats", "model_prob": 0.58,
            "confidence": 0.74, "line_label": "6+ Ks", "strength": "strong",
            "market_verdict": market_verdict, "reasons": ["29% K rate"]}


def _hr(game_pk=555):
    return {"game_pk": game_pk, "player": "Big Slugger", "player_id": 42,
            "player_team": "NYY", "market_type": "player_home_run", "line": 1,
            "threshold_mode": "at_least", "side": "YES", "confidence": 0.7,
            "headline": "BACK Slugger", "model_prob": 0.19, "reasons": ["power"]}


def _game(pk=555):
    return {"game_id": pk, "home_team": "Toronto Blue Jays",
            "away_team": "New York Yankees",
            "game_datetime": "2026-07-07T23:07:00Z"}


def _board(pk=555):
    return {"as_of": 1000.0, "games": [{
        "game_pk": pk, "home_team": "Toronto Blue Jays",
        "away_team": "New York Yankees", "state": "pregame",
        "game_datetime": "2026-07-07T23:07:00Z",
        "home_pitcher": "Ace Starter", "away_pitcher": "Soft Tosser",
        "intel": [], "theses": [], "theses_status": None, "theses_reason": ""}]}


def test_preliminary_publish_marks_stage_and_withholds_batter_props():
    mem = MarketMemory(":memory:")
    try:
        # Early window (final=False): only the pitcher-K angle publishes, as
        # preliminary; the batter HR angle is withheld until lineups post.
        assert publish_game_angles(mem, _game(), [_k(), _hr()], final=False) == 1
        rows = mem.output_feed.angles_for_game(555)
        assert len(rows) == 1
        view = angle_view(rows[0])
        assert view["market_type"] == "player_strikeouts"
        assert view["stage"] == "preliminary"
        assert view["pending"] == ["confirmed_lineup"]
        assert view["caveat"] and "Preliminary" in view["caveat"]
        assert view["invalidated"] is False
    finally:
        mem.close()


def test_preliminary_matures_in_place_to_final_same_angle_id():
    mem = MarketMemory(":memory:")
    try:
        publish_game_angles(mem, _game(), [_k(market_verdict=None)], final=False)
        prelim = mem.output_feed.angles_for_game(555)[0]
        assert prelim["stage"] == "preliminary"
        # market_line pending too (no verdict priced yet).
        assert angle_view(prelim)["pending"] == ["confirmed_lineup", "market_line"]
        prelim_id = prelim["angle_id"]

        # Lineups confirm AND lines have priced both (calibrated_prob — staging
        # is firm-aware: only a priced card stages final): the K angle matures
        # IN PLACE (same id), the batter angle enters as a fresh final.
        firm_k = {**_k(), "calibrated_prob": 0.61}
        firm_hr = {**_hr(), "calibrated_prob": 0.2}
        assert publish_game_angles(mem, _game(), [firm_k, firm_hr],
                                   final=True) == 2
        rows = {r["market_type"]: r for r in mem.output_feed.angles_for_game(555)}
        assert rows["player_strikeouts"]["angle_id"] == prelim_id     # SAME id
        assert rows["player_strikeouts"]["stage"] == "final"
        assert angle_view(rows["player_strikeouts"])["pending"] == []
        assert rows["player_strikeouts"]["caveat"] is None
        assert rows["player_strikeouts"]["market_verdict"] == "+EV"    # refreshed
        assert rows["player_home_run"]["stage"] == "final"
    finally:
        mem.close()


def test_final_angle_is_immutable_never_downgraded():
    mem = MarketMemory(":memory:")
    try:
        publish_game_angles(mem, _game(), [_k()], final=True)
        first = mem.output_feed.angles_for_game(555)[0]
        # A later preliminary re-attempt for the same identity is a no-op.
        assert publish_game_angles(mem, _game(), [_k(market_verdict=None)],
                                   final=False) == 1
        after = mem.output_feed.angles_for_game(555)[0]
        assert after == first                       # untouched, still final
    finally:
        mem.close()


def test_append_or_mature_return_codes():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.output_feed
        from output_feed.schema import angle_row
        pre = angle_row(_k(), _game(), published_at="t", stage="preliminary",
                        pending=["confirmed_lineup"])
        fin = angle_row(_k(), _game(), published_at="t", stage="final")
        assert repo.append_or_mature(pre) == "inserted"
        assert repo.append_or_mature(pre) == "preliminary"   # stays stable
        assert repo.append_or_mature(fin) == "matured"
        assert repo.append_or_mature(fin) == "final"         # immutable
    finally:
        mem.close()


def test_invalidate_is_idempotent_and_flags_buyer_protection():
    mem = MarketMemory(":memory:")
    try:
        publish_game_angles(mem, _game(), [_k()], final=False)
        angle_id = mem.output_feed.angles_for_game(555)[0]["angle_id"]
        assert invalidate_game_angles(mem, [angle_id], "scratched") == 1
        assert invalidate_game_angles(mem, [angle_id], "scratched") == 0  # again
        view = angle_view(mem.output_feed.get_angle(angle_id))
        assert view["invalidated"] is True
        assert view["invalidated_reason"] == "scratched"
        assert view["invalidated_at"]
    finally:
        mem.close()


def test_reader_game_view_purchasable_on_preliminary_and_reports_stage():
    mem = MarketMemory(":memory:")
    try:
        # No angles yet → not purchasable.
        feed = build_feed(mem, board=_board(), now_fn=lambda: 2000.0)
        g = feed["games"][0]
        assert g["purchasable"] is False and g["n_angles"] == 0
        assert g["stage"] is None

        # Preliminary K published → purchasable immediately, stage=preliminary,
        # pending surfaced at the game level.
        publish_game_angles(mem, _game(), [_k()], final=False)
        feed = build_feed(mem, board=_board(), now_fn=lambda: 2000.0)
        g = feed["games"][0]
        assert g["purchasable"] is True and g["n_angles"] == 1
        assert g["stage"] == "preliminary"
        assert g["pending"] == ["confirmed_lineup"]
        assert g["invalidated_angle_ids"] == []
    finally:
        mem.close()


def test_reader_game_view_excludes_invalidated_from_purchasable():
    mem = MarketMemory(":memory:")
    try:
        publish_game_angles(mem, _game(), [_k()], final=False)
        angle_id = mem.output_feed.angles_for_game(555)[0]["angle_id"]
        invalidate_game_angles(mem, [angle_id], "scratched")
        feed = build_feed(mem, board=_board(), now_fn=lambda: 2000.0)
        g = feed["games"][0]
        # The only angle is dead → not purchasable, but the id is reported so a
        # prior buyer sees the honest update.
        assert g["purchasable"] is False and g["n_angles"] == 0
        assert g["stage"] is None
        assert g["invalidated_angle_ids"] == [angle_id]
    finally:
        mem.close()


def test_confirmed_early_split_sums_to_n_angles():
    """n_confirmed + n_early == n_angles: a firmed angle (calibrated by a real
    line) counts confirmed; an un-priced early read counts early."""
    mem = MarketMemory(":memory:")
    try:
        # Two live angles on one game: the K is firmed (calibrated_prob set),
        # the HR is a still-early read (no line yet).
        firmed = {**_k(), "calibrated_prob": 0.58}
        publish_game_angles(mem, _game(), [firmed, _hr()], final=True)
        feed = build_feed(mem, board=_board(), now_fn=lambda: 2000.0)
        g = feed["games"][0]
        assert g["n_angles"] == 2
        assert g["n_confirmed"] == 1 and g["n_early"] == 1
        assert g["n_confirmed"] + g["n_early"] == g["n_angles"]
    finally:
        mem.close()


def test_n_featured_counts_only_priced_non_pass_non_skip_picks():
    """n_featured is the ONE honest 'picks' count: priced, not a pass, not a
    skip, not voided. It excludes passes/skips even when they're confirmed, and
    always n_featured <= n_confirmed <= n_angles."""
    mem = MarketMemory(":memory:")
    try:
        # Four firmed (priced) angles + one early read on one game:
        #   - a real featured pick (solid grade, good tier)
        #   - a PASS (priced but we're sitting out)     → confirmed, not featured
        #   - a SKIP pick'em tier (priced)              → confirmed, not featured
        #   - a featured pick with grade/tier unset     → featured (no pass/skip)
        #   - an early read (no line)                   → neither
        cards = [
            {**_k(), "player": "RealPick", "player_id": 1,
             "calibrated_prob": 0.6, "grade": "solid", "pickem_tier": "good"},
            {**_k(), "player": "Passer", "player_id": 2,
             "calibrated_prob": 0.55, "grade": "pass", "pickem_tier": "good"},
            {**_k(), "player": "Skipper", "player_id": 3,
             "calibrated_prob": 0.55, "grade": "solid", "pickem_tier": "skip"},
            {**_k(), "player": "Bare", "player_id": 4, "calibrated_prob": 0.58},
            {**_k(), "player": "EarlyRead", "player_id": 5},   # no calibrated_prob
        ]
        publish_game_angles(mem, _game(), cards, final=True)
        feed = build_feed(mem, board=_board(), now_fn=lambda: 2000.0)
        g = feed["games"][0]
        assert g["n_angles"] == 5
        assert g["n_confirmed"] == 4          # the four priced ones
        assert g["n_featured"] == 2           # RealPick + Bare only
        assert g["n_featured"] <= g["n_confirmed"] <= g["n_angles"]
    finally:
        mem.close()


def test_n_featured_is_zero_when_a_game_is_only_passes_and_early_reads():
    mem = MarketMemory(":memory:")
    try:
        cards = [
            {**_k(), "player": "Passer", "player_id": 1,
             "calibrated_prob": 0.55, "grade": "pass"},
            {**_k(), "player": "EarlyRead", "player_id": 2},   # no line
        ]
        publish_game_angles(mem, _game(), cards, final=True)
        feed = build_feed(mem, board=_board(), now_fn=lambda: 2000.0)
        g = feed["games"][0]
        assert g["n_featured"] == 0           # honest zero, still populated
        assert g["n_angles"] == 2 and g["n_confirmed"] == 1
    finally:
        mem.close()


def test_confirmed_early_are_none_when_the_durable_store_is_unwired():
    """With no durable output_feed repo, the split is absent (None) so the site
    falls back to n_angles rather than trusting a fabricated zero."""
    from output_feed.reader import _free_game_view
    board_game = _board()["games"][0]
    board_game["theses_status"] = "ready"
    board_game["theses"] = [{"headline": "x"}]
    view = _free_game_view(board_game, memory=None)
    assert view["n_angles"] == 1
    assert view["n_confirmed"] is None and view["n_early"] is None
    assert view["n_featured"] is None


def test_is_confirmed_reads_either_firm_stamp():
    """A row is confirmed on EITHER a calibrated_prob or a firmed_at stamp;
    an early read (model_prob only, no line) is not."""
    from output_feed.reader import _is_confirmed
    assert _is_confirmed({"calibrated_prob": 0.58}) is True
    assert _is_confirmed({"firmed_at": "2026-07-07T22:00:00Z"}) is True
    assert _is_confirmed({"model_prob": 0.58}) is False
    assert _is_confirmed({}) is False


def test_honest_odds_fields_round_trip_through_the_feed():
    """Migration 40 columns: grade + calibrated/fair/book odds + simple_call
    persist and read back through angle_view (additive, None on old rows)."""
    from output_feed.schema import angle_row, angle_view
    from store.market_memory import MarketMemory
    mem = MarketMemory(":memory:")
    try:
        card = {"game_pk": 77, "player": "Logan Webb", "player_id": 5,
                "player_team": "SF", "market_type": "player_strikeouts",
                "side": "NO", "line": 5.5, "line_label": "over 5.5 K",
                "confidence": 0.7, "grade": "prime", "calibrated_prob": 0.68,
                "fair_american": -213, "book_american": -150,
                "ev_pct_offered": 0.13,
                "simple_call": "Logan Webb under 5.5 strikeouts — we make it "
                               "68% (fair -213); books say -150 → value on "
                               "our side",
                "pickem_tier": "top",
                "pickem_call": "Logan Webb under 5.5 strikeouts — 68% to hit "
                               "· top pick"}
        mem.output_feed.append(angle_row(
            card, {"home_team": "LAD", "away_team": "SF",
                   "game_datetime": "2026-07-08T23:07:00Z"},
            date_ct="2026-07-08", published_at="2026-07-08T16:00:00Z"))
        row = mem.output_feed.angles_for_game(77)[0]
        view = angle_view(row)
        assert view["grade"] == "prime"
        assert view["calibrated_prob"] == 0.68
        assert view["fair_american"] == -213
        assert view["book_american"] == -150
        assert view["ev_pct_offered"] == 0.13
        assert "value on our side" in view["simple_call"]
        # Pick'em-lens fields (migration 41) round-trip too.
        assert view["pickem_tier"] == "top"
        assert "68% to hit" in view["pickem_call"]
    finally:
        mem.close()
