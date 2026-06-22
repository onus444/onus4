"""The 60-minute thesis card embed and its delivery hook in due_deliveries."""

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


def test_card_says_no_angles_when_empty():
    desc = thesis_card_embed({"away_team": "A", "home_team": "B"}, [])["description"]
    assert "No strong prop angles" in desc


def test_due_deliveries_emits_thesis_card_before_props_card():
    # With the Kalshi pipeline ON, both cards deliver, thesis first.
    now = 1_000_000.0
    game = {"game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
            "venue": "PNC", "state": "pregame",
            "game_datetime": _iso(now + 30 * 60), "actionable_props": []}
    board = {"games": [game], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60,
                                kalshi_pipeline_enabled=True)

    calls = []

    def thesis_fn(g):
        calls.append(g["game_pk"])
        return thesis_card_embed(g, [_card()])

    specs, _ = due_deliveries(board, now, cfg, {}, "2026-06-21",
                              thesis_fn=thesis_fn)
    titles = [s["embed"]["title"] for s in specs]
    assert calls == [1]                        # thesis_fn invoked once for the game
    # Thesis card precedes the props-ready card.
    t_idx = next(i for i, t in enumerate(titles) if "today's angles" in t)
    p_idx = next(i for i, t in enumerate(titles) if "bet these" in t)
    assert t_idx < p_idx


def test_due_deliveries_thesis_only_when_kalshi_disabled():
    # Default (Kalshi pipeline OFF): the thesis card is the whole deliverable —
    # no Kalshi-specific props-ready card.
    now = 1_000_000.0
    game = {"game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
            "venue": "PNC", "state": "pregame",
            "game_datetime": _iso(now + 30 * 60), "actionable_props": []}
    board = {"games": [game], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)  # flag absent → off

    specs, _ = due_deliveries(board, now, cfg, {}, "2026-06-21",
                              thesis_fn=lambda g: thesis_card_embed(g, [_card()]))
    titles = [s["embed"]["title"] for s in specs]
    assert any("today's angles" in t for t in titles)        # thesis card present
    assert not any("bet these" in t for t in titles)         # no props-ready card


def test_thesis_fn_not_called_before_lead_window():
    now = 1_000_000.0
    game = {"game_pk": 1, "home_team": "P", "away_team": "C", "state": "pregame",
            "game_datetime": _iso(now + 180 * 60)}
    board = {"games": [game], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)
    calls = []
    due_deliveries(board, now, cfg, {}, "2026-06-21",
                   thesis_fn=lambda g: calls.append(g) or None)
    assert calls == []                         # 3h out, 60-min lead → not yet
