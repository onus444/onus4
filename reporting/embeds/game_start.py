"""Game-start Discord card: "⚾ first pitch soon / now live" + the props the
system identified for that game.

Pure presentation: given one live-board game entry (teams, start time, state, and
its list of identified props with the system's standing recommendation), render a
phone-readable embed. No data access, no niche logic — the niche assembles the
board, this only formats it.
"""

from __future__ import annotations

from reporting.embeds.style import BAD, GOOD, make_embed, pct


def _prop_line(prop: dict) -> str:
    """One identified prop as a single bettable line: side, player + prop, line,
    model probability, confidence."""
    player = prop.get("player") or "?"
    label = prop.get("label") or prop.get("market_type") or "prop"
    line = prop.get("line")
    line_str = f" {line}" if line is not None else ""
    direction = prop.get("direction") or "—"
    model_prob = prop.get("model_prob")
    prob_str = pct(model_prob) if isinstance(model_prob, (int, float)) else "—"
    conf = prop.get("confidence")
    conf_str = (f" · conf {conf:.2f}"
                if isinstance(conf, (int, float)) else "")
    return f"**{direction}** {player} — {label}{line_str} · model {prob_str}{conf_str}"


def game_start_embed(game: dict, kind: str = "pregame") -> dict:
    """Embed for one game about to start (``kind='pregame'``) or just gone live
    (``kind='live'``). Lists every identified prop; says so plainly when none."""
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    venue = game.get("venue")
    if kind == "live":
        emoji, color, head = "🔴", BAD, "NOW LIVE"
    else:
        emoji, color, head = "⚾", GOOD, "First pitch soon"
    title = f"{emoji} MLB · {away} @ {home} — {head}"

    props = game.get("props") or []
    if props:
        body = "\n".join(_prop_line(p) for p in props[:12])
    else:
        body = "_No props identified for this game yet._"

    fields = [("Identified props", body, False)]
    if venue:
        fields.append(("Venue", str(venue), True))
    return make_embed(title, fields, color, footer_niche="mlb")
