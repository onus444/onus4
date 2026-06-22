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


def _game(now, minutes_out=30, **kw):
    g = {"game_pk": 1, "home_team": "Pirates", "away_team": "Cubs",
         "venue": "PNC", "state": "pregame",
         "game_datetime": _iso(now + minutes_out * 60), "actionable_props": []}
    g.update(kw)
    return g


def test_due_deliveries_emits_thesis_card_before_props_card():
    # With the Kalshi pipeline ON, both cards deliver, the angles card (rendered
    # from the board's cached theses) first.
    now = 1_000_000.0
    board = {"games": [_game(now, theses=[_card()])], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60,
                                kalshi_pipeline_enabled=True)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    titles = [s["embed"]["title"] for s in specs]
    t_idx = next(i for i, t in enumerate(titles) if "today's angles" in t)
    p_idx = next(i for i, t in enumerate(titles) if "bet these" in t)
    assert t_idx < p_idx
    assert "pregame:1" in state                # a real delivery → deduped


def test_due_deliveries_thesis_only_when_kalshi_disabled():
    # Default (Kalshi pipeline OFF): the angles card is the whole deliverable —
    # no Kalshi-specific props-ready card.
    now = 1_000_000.0
    board = {"games": [_game(now, theses=[_card()])], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)  # flag absent → off
    specs, _ = due_deliveries(board, now, cfg, {}, "2026-06-21")
    titles = [s["embed"]["title"] for s in specs]
    assert any("today's angles" in t for t in titles)        # angles card present
    assert not any("bet these" in t for t in titles)         # no props-ready card


def test_pregame_not_marked_until_angles_ready():
    # A game in the window whose angles aren't cached yet (empty theses) with
    # Kalshi off pushes nothing and is left UNMARKED, so the next scan retries —
    # the core fix for "no angles on a mid-day start".
    now = 1_000_000.0
    board = {"games": [_game(now, theses=[])], "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    assert not any("today's angles" in s["embed"]["title"] for s in specs)
    assert "pregame:1" not in state            # not deduped → will retry
    # Once the niche has cached the angles, the next scan delivers and marks it.
    board["games"][0]["theses"] = [_card()]
    specs2, state2 = due_deliveries(board, now, cfg, state, "2026-06-21")
    assert any("today's angles" in s["embed"]["title"] for s in specs2)
    assert "pregame:1" in state2


def test_no_angles_card_before_lead_window():
    now = 1_000_000.0
    board = {"games": [_game(now, minutes_out=180, theses=[_card()])],
             "top_candidates": []}
    cfg = types.SimpleNamespace(mlb_game_alert_lead_minutes=60)
    specs, state = due_deliveries(board, now, cfg, {}, "2026-06-21")
    assert not any("today's angles" in s["embed"]["title"] for s in specs)
    assert "pregame:1" not in state            # 3h out → not in window yet
