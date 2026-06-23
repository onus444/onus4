"""The thesis (angles) card embed + its delivery in due_deliveries: a ready
angles card, a definitive 'no angles' card with a reason, and a pending game held
back (nothing pushed, not deduped) so it's retried."""

import types
from datetime import datetime, timezone

from niches.mlb.game_schedule import due_deliveries
from reporting.embeds.thesis_card import thesis_card_embed


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _card(headline="BACK — Ace racks up strikeouts", url=None, same_line=True):
    d = {"headline": headline, "side": "YES",
         "summary_line": "model 80% vs typical 45% (edge +35%)",
         "reasons": ["Ace: 11.0 K/9 x 6.0 IP = 7.3 expected K"],
         "market_type": "player_strikeouts", "line": 5.5}
    if url:
        d.update(kalshi_url=url, kalshi_line=6.5, kalshi_same_line=same_line)
    return d


def _game(now, minutes_out=30, **kw):
    g = {"game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
         "venue": "PNC", "state": "pregame",
         "game_datetime": _iso(now + minutes_out * 60), "actionable_props": []}
    g.update(kw)
    return g


def test_card_renders_theses_and_kalshi_link():
    game = {"away_team": "Cubs", "home_team": "Pirates",
            "game_datetime": _iso(2_000_000_000)}
    embed = thesis_card_embed(game, [_card(url="http://k/so", same_line=False)])
    assert "today's angles" in embed["title"]
    desc = embed["description"]
    assert "BACK — Ace racks up strikeouts" in desc
    assert "edge +35%" in desc
    assert "Bet YES on Kalshi" in desc
    assert "their line 6.5" in desc        # near-match line flagged


def test_card_shows_expected_metric_confidence_and_strength():
    card = {"headline": "BACK — Ace racks up strikeouts", "side": "YES",
            "summary_line": "x", "line": 5.5, "threshold_mode": "over",
            "expected_display": "7.3 K", "expected_stat": "K",
            "confidence_pct": 71, "strength": "strong"}
    desc = thesis_card_embed({"away_team": "C", "home_team": "P"}, [card])[
        "description"]
    assert "Expected **7.3 K**" in desc
    assert "over 5.5 K" in desc
    assert "confidence 71%" in desc
    assert "strong" in desc


def test_empty_card_states_no_angles_with_reason():
    desc = thesis_card_embed({"away_team": "A", "home_team": "B"}, [],
                             reason="lineups posted, but nobody cleared")[
        "description"]
    assert "No angles for this game" in desc
    assert "lineups posted, but nobody cleared" in desc


def test_ready_angles_card_before_props_card():
    # Kalshi ON: the ready angles card precedes the props-ready card; each dedups
    # on its own key.
    now = 1_000_000.0
    board = {"games": [_game(now, theses=[_card()], theses_status="ready")],
             "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60,
                                kalshi_pipeline_enabled=True)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    titles = [s["embed"]["title"] for s in specs]
    t_idx = next(i for i, t in enumerate(titles) if "today's angles" in t)
    p_idx = next(i for i, t in enumerate(titles) if "bet these" in t)
    assert t_idx < p_idx
    assert "angles:1" in state and "props:1" in state


def test_angles_only_when_kalshi_disabled():
    # Default (Kalshi OFF): the angles card is the whole deliverable.
    now = 1_000_000.0
    board = {"games": [_game(now, theses=[_card()], theses_status="ready")],
             "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)  # flag absent → off
    specs, _ = due_deliveries(board, now, cfg, {}, "2026-06-21")
    titles = [s["embed"]["title"] for s in specs]
    assert any("today's angles" in t for t in titles)
    assert not any("bet these" in t for t in titles)


def test_pending_game_not_marked_then_delivers_when_ready():
    # No verdict yet (pending) → nothing pushed, not deduped → retried. Once the
    # niche caches a ready verdict, the next scan delivers and marks it. The core
    # fix for "really keep trying a coming-up game".
    now = 1_000_000.0
    board = {"games": [_game(now)], "top_candidates": []}   # no theses/status
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    assert not any("today's angles" in s["embed"]["title"] for s in specs)
    assert "angles:1" not in state             # not deduped → will retry
    board["games"][0].update(theses=[_card()], theses_status="ready")
    specs2, state2 = due_deliveries(board, now, cfg, state, "2026-06-21")
    assert any("today's angles" in s["embed"]["title"] for s in specs2)
    assert "angles:1" in state2


def test_empty_verdict_delivers_no_angles_card_once():
    # A definitive 'empty' verdict pushes a clear 'no angles' card (with reason)
    # and dedups so it isn't repeated.
    now = 1_000_000.0
    board = {"games": [_game(now, theses=[], theses_status="empty",
                             theses_reason="no usable data")],
             "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    descs = [s["embed"]["description"] for s in specs]
    assert any("No angles for this game" in d for d in descs)
    assert any("no usable data" in d for d in descs)
    assert "angles:1" in state
    specs2, _ = due_deliveries(board, now, cfg, state, "2026-06-21")
    assert not any("today's angles" in s["embed"]["title"] for s in specs2)


def test_no_angles_before_lead_window():
    now = 1_000_000.0
    board = {"games": [_game(now, minutes_out=180, theses=[_card()],
                             theses_status="ready")], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    assert not any("today's angles" in s["embed"]["title"] for s in specs)
    assert "angles:1" not in state             # 3h out → not in window yet
