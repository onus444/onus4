"""Compact prediction card for niche Discord channels."""

from __future__ import annotations

from reporting.embeds.style import EDGE, GOOD, WARN, make_embed, pct, prob_line, rel_time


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


def _cents(price) -> str | None:
    """A 0-1 probability/price as Kalshi cents (0.62 -> '62c'), or None."""
    if not isinstance(price, (int, float)):
        return None
    return f"{round(float(price) * 100)}c"


def _action_line(direction: str, final: float, market) -> str | None:
    """A place-it-yourself action line: which side, the current market price for
    that side, and the model's edge in cents. None when the book has no quotes.

    YES is bought at the ask; NO at (1 - bid). Edge is the model's probability for
    the chosen side minus what the market charges for it — the gap the operator is
    paid for. Shown in cents because that's how Kalshi prices."""
    yes_bid = getattr(market, "yes_bid", None)
    yes_ask = getattr(market, "yes_ask", None)
    if direction == "YES":
        price = yes_ask
        model_side = final
    else:
        price = (1.0 - yes_bid) if isinstance(yes_bid, (int, float)) else None
        model_side = 1.0 - final
    if not isinstance(price, (int, float)):
        return None
    edge = model_side - price
    sign = "+" if edge >= 0 else "-"
    return (f"Buy {direction} ~{_cents(price)} · model {round(model_side * 100)}%"
            f" · edge {sign}{round(abs(edge) * 100)}c")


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
    bet_type = _bet_type(prediction, market)
    fields = [
        ("Call", call_value, False),
        (f"P({yes_meaning})", prob_line(quant, final, adj), False),
    ]
    # The exact Kalshi ticker + a place-it-yourself action line, so the operator
    # can go straight to the market and size by the model's edge.
    action = _action_line(direction, final, market)
    if action:
        fields.append(("Place on Kalshi", action, False))
    fields.append(("Market", f"`{getattr(market, 'market_id', '') or '?'}`",
                   False))
    if bet_type:
        fields.append(("Bet Type", bet_type, True))
    fields += [
        ("Confidence", conf_str, True),
        ("Closes", rel_time(getattr(market, "close_time", None)), True),
    ]
    accepted = bool(getattr(decision, "accepted", False))
    color = GOOD if accepted else WARN
    return make_embed(title, fields, color, footer_niche=niche)
