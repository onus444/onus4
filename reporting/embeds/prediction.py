"""Compact prediction card for niche Discord channels.

Phone-first and human-first: the card leads with two plain sentences — what the
system decided and why, and literally how to place the bet on Kalshi — followed
by a clickable market link and a few at-a-glance fields. No bullet dumps; the
detail lives on the dashboard.
"""

from __future__ import annotations

from reporting.bet_instructions import decision_summary, placement_instruction
from reporting.embeds.style import GOOD, WARN, make_embed, pct, prob_line, rel_time
from venues.kalshi_links import kalshi_market_url


def _bet_type(prediction, market) -> str | None:
    """The kind of bet, for a clear at-a-glance "Type" line. Prefers the human
    label discovery stamped into market metadata (e.g. "Game Winner"); falls
    back to a title-cased ``market_type`` from the prediction features. Niche-
    agnostic — the embed never imports a niche."""
    meta = getattr(market, "raw", {}) or {}
    meta = meta.get("metadata", {}) if isinstance(meta, dict) else {}
    label = meta.get("bet_type")
    if label:
        return str(label)
    feats = getattr(prediction, "features", {}) or {}
    mt = feats.get("market_type") or meta.get("market_type")
    return str(mt).replace("_", " ").title() if mt else None


def _kalshi_url(market) -> str | None:
    """The market's Kalshi page, built from the live ticker parts. The Kalshi
    market object (carried in ``market.raw``) holds the reliable event_ticker;
    the link module derives the series from it."""
    raw = getattr(market, "raw", {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    market_id = getattr(market, "market_id", "") or ""
    return kalshi_market_url(
        market_id,
        series_ticker=raw.get("series_ticker"),
        event_ticker=raw.get("event_ticker"))


def prediction_card(niche: str, prediction, market, decision, labels=None) -> dict:
    """Phone-friendly: a clickable headline, two plain sentences, and a few
    compact fields.

    ``labels`` is an optional :class:`engine.outcome_labels.OutcomeLabels` naming
    what YES/NO mean (e.g. "Colorado Rockies win"), so the bare direction is
    legible against a generic matchup title."""
    final = getattr(prediction, "final_prob", None)
    quant = getattr(prediction, "quant_prob", None)
    if final is None:
        final = quant or 0.5
    direction = "YES" if final > 0.5 else "NO"
    conf = getattr(prediction, "confidence", None)
    adj = getattr(prediction, "ai_adjustment", None)
    title_text = (getattr(market, "title", None) or getattr(market, "market_id", "")
                  or "?")[:80]
    emoji = "🟢" if direction == "YES" else "🔴"
    title = f"{emoji} {niche.upper()} · {title_text} — {direction} {pct(final)}"
    url = _kalshi_url(market)

    # The two human sentences (Part 3): the call + why, then how to place it.
    # Each is omitted when there is nothing trustworthy to say, so the card only
    # carries them for data-backed, priced predictions.
    lines: list[str] = []
    summary = decision_summary(prediction)
    if summary:
        lines.append(f"**{summary}**")
    how_to = placement_instruction(direction, final, market, labels)
    if how_to:
        lines.append(how_to)
    if url:
        lines.append(f"🔗 [Open this market on Kalshi]({url})")
    description = "\n\n".join(lines)

    conf_str = f"{conf:.2f}" if isinstance(conf, (int, float)) else "—"
    meaning = labels.for_direction(direction) if labels is not None else None
    yes_meaning = labels.yes if labels is not None else "YES"
    bet_type = _bet_type(prediction, market)
    fields: list[tuple[str, str, bool]] = [
        ("Call", (f"{direction} — {meaning}" if meaning else direction), False),
        (f"P({yes_meaning})", prob_line(quant, final, adj), True),
        ("Confidence", conf_str, True),
    ]
    if bet_type:
        fields.append(("Bet Type", bet_type, True))
    fields.append(("Closes", rel_time(getattr(market, "close_time", None)), True))
    fields.append(("Market", f"`{getattr(market, 'market_id', '') or '?'}`", False))

    accepted = bool(getattr(decision, "accepted", False))
    color = GOOD if accepted else WARN
    return make_embed(title, fields, color, footer_niche=niche,
                      description=description, url=url or "")
