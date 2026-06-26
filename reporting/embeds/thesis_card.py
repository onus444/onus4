"""The 60-minute "today's angles on this game" card — the thesis product.

When a game crosses into its delivery window (~1h before first pitch), the system
has resolved the game's cast and generated data-backed, venue-agnostic prop
theses (how each key player's prop is likely to land, and why). This card leads
with those theses — usable on any sportsbook — and, where Kalshi happens to list
the prop, folds in a tap-to-bet link as a bonus.

Pure presentation: it renders already-built thesis card dicts (see
``MatchedThesis.to_dict``). No data access, no niche logic, no pricing.
"""

from __future__ import annotations

from core.timefmt import iso_to_epoch
from niches.mlb.labels import prop_line_label
from reporting.embeds.style import EDGE, clock_time, make_embed

# How many theses to show on one card (strongest conviction first). Sized to
# cover a full game's projected cast (both starters + posted lineups) so the
# card delivers a prop idea for every player; Discord caps the rendered length.
_MAX_THESES = 24


def _line_str(t: dict) -> str:
    """The prop line as the book quotes it: '2+ total bases', 'over 5.5 K'. Uses
    the line label the thesis already stamped (the single source of truth);
    recomputes from the canonical formatter only for older dicts that lack it."""
    label = t.get("line_label")
    if label:
        return label
    return prop_line_label(t.get("line"), t.get("threshold_mode"),
                           t.get("expected_stat") or "")


def _thesis_block(t: dict) -> str:
    """One thesis: headline, the expected metric + confidence + strength (the
    at-a-glance decision line), the model-vs-typical summary, the data reasons,
    and the Kalshi bet link when the venue lists it."""
    strength = "🟢 strong" if t.get("strength") == "strong" else "⚪ lean"
    team = f"`{t.get('player_team')}` " if t.get("player_team") else ""
    bits = [f"{team}**{t.get('headline') or 'thesis'}**  ·  {strength}"]
    exp = t.get("expected_display")
    if exp:
        conf = t.get("confidence_pct")
        conf_note = f"  ·  confidence {conf}%" if conf is not None else ""
        slot = t.get("batting_order_display")
        slot_note = f"  ·  {slot}" if slot else ""
        bits.append(
            f"📊 Expected **{exp}**  ·  line {_line_str(t)}{slot_note}{conf_note}")
    summary = t.get("summary_line")
    if summary:
        bits.append(summary)
    for reason in (t.get("reasons") or [])[:2]:
        bits.append(f"• {reason}")
    url = t.get("kalshi_url")
    if url:
        side = (t.get("side") or "").upper()
        kl = t.get("kalshi_line")
        line_note = "" if t.get("kalshi_same_line", True) else f" (their line {kl})"
        bits.append(f"👉 [Bet {side} on Kalshi]({url}){line_note}")
    return "\n".join(bits)


def thesis_card_embed(game: dict, theses: list[dict],
                      reason: str | None = None) -> dict:
    """Embed for one game's angles (already conviction-ranked). ``game`` carries
    matchup + first-pitch fields; ``theses`` are card dicts. When the list is
    empty this is a definitive "no angles" card — ``reason`` (from the build
    classifier) states plainly why, so an empty card always explains itself."""
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    epoch = iso_to_epoch(game.get("game_datetime"))
    when = clock_time(epoch)
    title = f"🎯 MLB · {away} @ {home} — today's angles"
    theses = theses or []
    if theses:
        blocks = [_thesis_block(t) for t in theses[:_MAX_THESES]]
        body = "\n\n".join(blocks)
        description = (f"_First pitch {when}. Data-backed prop angles for the "
                       f"projected cast — good on any book, bet wherever you "
                       f"like._\n\n{body}")
    else:
        why = reason or ("the data doesn't favor a side worth betting")
        description = (f"_First pitch {when}._\n\n**No angles for this game.** "
                       f"The system went through the data and found no "
                       f"data-backed lean — {why}.")
    return make_embed(title, [], EDGE, footer_niche="mlb",
                      description=description)
