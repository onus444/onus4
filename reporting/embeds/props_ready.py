"""The 60-minute "bet these now" card for one game.

When a game crosses into its research/delivery window (~1h before first pitch),
the system has run the full pipeline on its props and ranked the soft spots. This
card delivers that shortlist: for each recommended prop, the side, the one-sentence
reason, the model's edge, and a tap-through link to place it on Kalshi.

Pure presentation: it formats a single live-board game entry (whose props are
already priced, ranked, and carry a Kalshi link). No data access, no niche logic.
"""

from __future__ import annotations

from core.timefmt import iso_to_epoch
from reporting.embeds.style import EDGE, make_embed, pct, rel_time


def _prop_block(prop: dict) -> str:
    """One recommended prop as a compact, tap-to-bet block."""
    player = prop.get("player") or "?"
    label = prop.get("label") or prop.get("market_type") or "prop"
    line = prop.get("line")
    line_str = f" {line}" if line is not None else ""
    direction = (prop.get("direction") or "—").upper()
    model_prob = prop.get("model_prob")
    prob_str = pct(model_prob) if isinstance(model_prob, (int, float)) else "—"
    head = f"**{direction}** · {player} — {label}{line_str} · model {prob_str}"

    bits = [head]
    summary = (prop.get("summary") or "").strip()
    if summary:
        bits.append(summary)
    edge = prop.get("net_edge")
    if isinstance(edge, (int, float)):
        bits.append(f"edge {round(edge * 100):+d}¢ on the {direction} side")
    url = prop.get("kalshi_url")
    if url:
        bits.append(f"👉 [Bet {direction} on Kalshi]({url})")
    return "\n".join(bits)


def props_ready_embed(game: dict, now: float | None = None) -> dict:
    """Embed listing a game's recommended props (the ranked soft-spot shortlist),
    with how to place each one. Lists the actionable props best-first; says so
    plainly when none cleared the bar."""
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    venue = game.get("venue")
    epoch = iso_to_epoch(game.get("game_datetime"))
    when = rel_time(epoch) if epoch else "soon"
    title = f"⚾ MLB · {away} @ {home} — bet these (first pitch {when})"

    props = game.get("actionable_props") or []
    if props:
        instructions = ("Tap a link, choose the **side shown**, and size to your "
                        "edge. Ranked best-first.")
        blocks = "\n\n".join(_prop_block(p) for p in props[:5])
        description = f"{instructions}\n\n{blocks}"
    else:
        description = ("_No prop cleared the bar for this game — the model didn't "
                       "find a confident edge._")

    fields = []
    if venue:
        fields.append(("Venue", str(venue), True))
    fields.append(("Props", str(len(props)), True))
    return make_embed(title, fields, EDGE, footer_niche="mlb",
                      description=description)
