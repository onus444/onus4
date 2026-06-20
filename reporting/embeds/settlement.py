"""Compact settlement card for niche Discord channels."""

from __future__ import annotations

from reporting.embeds.style import BAD, GOOD, WARN, make_embed, pct


def settlement_card(
    niche: str,
    market_id: str,
    outcome_yes: bool,
    pnl: float,
    prediction_prob: float,
    *,
    title: str = "",
    decision: dict | None = None,
    labels=None,
    bet_type: str | None = None,
) -> dict:
    """Phone-friendly resolution: verdict in the title, essentials below.

    ``labels`` is an optional :class:`engine.outcome_labels.OutcomeLabels` so the
    resolved outcome and our call name the side ("Colorado Rockies did not win")
    instead of a bare YES/NO against a generic matchup title."""
    outcome = "YES" if outcome_yes else "NO"
    lean_correct = (prediction_prob >= 0.5) == outcome_yes
    display = (title or market_id)[:72]
    outcome_meaning = labels.for_outcome(outcome_yes) if labels is not None else None
    settled_phrase = (f"Settled {outcome} — {outcome_meaning}"
                      if outcome_meaning else f"Settled {outcome}")

    if decision and decision.get("correct") is not None:
        verdict_ok = bool(decision.get("correct"))
        emoji = "✅" if verdict_ok else "❌"
        call_dir = decision.get("direction", "?")
        call_p = float(decision.get("probability", prediction_prob))
        title_line = (f"{emoji} {niche.upper()} · {display} — {settled_phrase}")
        call_meaning = (labels.for_direction(call_dir)
                        if labels is not None else None)
        call_str = (f"{call_dir} ({call_meaning})" if call_meaning
                    else call_dir)
        verdict = (f"Our call: {call_str} at {pct(call_p)} — "
                   f"{'correct' if verdict_ok else 'wrong'}")
        brier = decision.get("brier_contribution")
        if brier is not None:
            verdict += f" · Brier {brier:.2f}"
    else:
        emoji = "✅" if lean_correct else "❌"
        title_line = f"{emoji} {niche.upper()} · {display} — {settled_phrase}"
        verdict = (f"Predicted {pct(prediction_prob)} — "
                   f"{'correct' if lean_correct else 'wrong'}")

    if lean_correct:
        color = GOOD
    elif pnl < -0.005:
        color = BAD
    else:
        color = WARN

    fields = [("Verdict", verdict, False)]
    if outcome_meaning:
        fields.append(("Outcome", f"{outcome} — {outcome_meaning}", False))
    if bet_type:
        fields.append(("Bet Type", bet_type, True))
    fields.append(("Paper P&L", f"${pnl:+.2f}", True))
    return make_embed(title_line, fields, color, footer_niche=niche)
