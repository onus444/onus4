"""The daily "today's games" preview card.

Posted once at the start of the operator's day so they can see, up front, which
games the system will work that day. It is a heads-up, not a bet list — the
full-pipeline props and betting instructions for each game arrive in their own
card ~1 hour before that game's first pitch.

Pure presentation: it renders a list of game dicts (already filtered + sorted by
the niche). No data access, no niche imports.
"""

from __future__ import annotations

from core.timefmt import iso_to_epoch
from reporting.embeds.style import INFO, make_embed, rel_time


def _game_line(game: dict) -> str:
    """One scheduled game as a single line: matchup and first-pitch (relative)."""
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    epoch = iso_to_epoch(game.get("game_datetime"))
    when = rel_time(epoch) if epoch else "TBD"
    return f"• **{away} @ {home}** — first pitch {when}"


def slate_preview_embed(games: list[dict]) -> dict:
    """Embed listing today's games (the niche passes them already filtered to
    not-yet-final and sorted soonest-first). Returns a 'no games' card when the
    list is empty."""
    games = games or []
    title = f"📅 MLB · Today's slate — {len(games)} game(s)"
    if games:
        body = "\n".join(_game_line(g) for g in games[:20])
        description = (f"{body}\n\n_Props + betting instructions for each game "
                       f"arrive ~1 hour before its first pitch._")
    else:
        description = "_No MLB games scheduled today._"
    return make_embed(title, [], INFO, footer_niche="mlb",
                      description=description)
