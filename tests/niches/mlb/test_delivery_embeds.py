"""The two game-driven delivery cards: the daily slate preview and the
60-minute props-ready card."""

from datetime import datetime, timezone

from reporting.embeds.props_ready import props_ready_embed
from reporting.embeds.slate_preview import slate_preview_embed


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def test_slate_preview_lists_games():
    games = [{"away_team": "Cubs", "home_team": "Pirates",
              "game_datetime": _iso(2_000_000_000)},
             {"away_team": "Mets", "home_team": "Phillies",
              "game_datetime": _iso(2_000_001_000)}]
    embed = slate_preview_embed(games)
    assert "Today's slate — 2 game(s)" in embed["title"]
    assert "Cubs @ Pirates" in embed["description"]
    assert "Mets @ Phillies" in embed["description"]
    # First-pitch times are shown in Central wall-clock time (the operator's zone).
    desc = embed["description"]
    assert "first pitch" in desc
    assert ("CDT" in desc or "CST" in desc)


def test_slate_preview_shows_pitching_matchup_when_known():
    games = [{"away_team": "Yankees", "home_team": "Red Sox",
              "game_datetime": _iso(2_000_000_000),
              "away_pitcher": "Gerrit Cole", "home_pitcher": "Brayan Bello"}]
    desc = slate_preview_embed(games)["description"]
    assert "SP: Gerrit Cole vs Brayan Bello" in desc


def test_slate_preview_handles_empty():
    embed = slate_preview_embed([])
    assert "0 game(s)" in embed["title"]
    assert "No MLB games" in embed["description"]


def test_props_ready_lists_recommendations_with_link():
    game = {
        "away_team": "Cubs", "home_team": "Pirates", "venue": "PNC Park",
        "game_datetime": _iso(2_000_000_000),
        "actionable_props": [{
            "player": "Paul Skenes", "label": "Pitcher Strikeouts",
            "line": 6.5, "direction": "YES", "model_prob": 0.63,
            "net_edge": 0.21, "summary": "Skenes is elite and the Cubs whiff a lot.",
            "kalshi_url": "https://kalshi.com/markets/kxmlbks/e1"}]}
    embed = props_ready_embed(game)
    desc = embed["description"]
    assert "Paul Skenes" in desc
    assert "Skenes is elite" in desc               # the one-sentence reason
    assert "kalshi.com/markets/kxmlbks/e1" in desc  # tap-to-bet link
    assert "edge +21¢" in desc                      # edge on the chosen side


def test_props_ready_says_when_no_props():
    game = {"away_team": "Cubs", "home_team": "Pirates",
            "game_datetime": _iso(2_000_000_000), "actionable_props": []}
    embed = props_ready_embed(game)
    assert "No prop cleared the bar" in embed["description"]
