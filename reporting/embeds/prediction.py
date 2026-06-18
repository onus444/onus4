"""Compact prediction card for niche Discord channels."""

from __future__ import annotations

from reporting.embeds.style import EDGE, GOOD, WARN, make_embed, pct, prob_line, rel_time


def prediction_card(niche: str, prediction, market, decision, labels=None) -> dict:
    """Phone-friendly: strong title line + 2 short fields.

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

    conf_str = f"{conf:.2f}" if isinstance(conf, (int, float)) else "—"
    # The "Call" field names the bet in plain language; the probability is
    # always P(YES) on the contract, labelled so "35%" can't be misread as
    # "35% chance of NO".
    meaning = labels.for_direction(direction) if labels is not None else None
    call_value = (f"{direction} — {meaning}" if meaning else direction)
    yes_meaning = labels.yes if labels is not None else "YES"
    fields = [
        ("Call", call_value, False),
        (f"P({yes_meaning})", prob_line(quant, final, adj), False),
        ("Confidence", conf_str, True),
        ("Closes", rel_time(getattr(market, "close_time", None)), True),
    ]
    accepted = bool(getattr(decision, "accepted", False))
    color = GOOD if accepted else WARN
    return make_embed(title, fields, color, footer_niche=niche)
