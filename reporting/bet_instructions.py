"""Human-facing sentences for a prediction: the call, and how to place it.

Single responsibility: turn a finished :class:`engine.prediction.Prediction`
(plus the live market) into at most two plain-English sentences a non-expert can
act on —

  1. ``decision_summary`` — what the system decided and why, in one sentence.
  2. ``placement_instruction`` — literally how to place the bet on Kalshi.

Both are presentation-neutral (no Discord/HTML), so the Discord reporter and the
dashboard render the identical wording. Each returns ``None`` when there is
nothing trustworthy to say (no AI/quant reasoning, or no live price), so callers
can simply skip the line — the two sentences only appear for data-backed,
priced predictions.
"""

from __future__ import annotations

from typing import Optional


def decision_summary(prediction) -> Optional[str]:
    """One plain sentence naming the call and the reason behind it.

    Prefers the AI orchestrator's one-sentence ``summary``; falls back to its
    legacy human reasoning, then the quant model's rationale. None when nothing
    human-readable exists (so the line is omitted rather than shown empty)."""
    adj = getattr(prediction, "ai_adjustment", None)
    candidates = (
        getattr(adj, "summary", "") if adj is not None else "",
        getattr(adj, "reasoning_human", "") if adj is not None else "",
        getattr(prediction, "rationale", ""),
    )
    for cand in candidates:
        cand = (cand or "").strip()
        if cand:
            return _one_sentence(cand)
    return None


def placement_instruction(direction: str, final_prob: Optional[float], market,
                          labels=None) -> Optional[str]:
    """Baby-terms: exactly how to place this bet on Kalshi, with the side and the
    current price. None when the book has no quote to anchor the price on (we
    never tell someone to buy at an unknown price)."""
    price = _side_price(direction, market)
    if price is None:
        return None
    meaning = None
    if labels is not None:
        try:
            meaning = labels.for_direction(direction)
        except Exception:  # noqa: BLE001 — labels are best-effort
            meaning = None
    side = (f"{direction} (“{meaning}”)" if meaning else direction)
    cents = max(1, min(99, round(price * 100)))
    return (f"To place it: open this market on Kalshi, choose the {side} side, "
            f"and buy at about {cents}¢ per contract — each winning "
            f"contract pays out $1.")


def _side_price(direction: str, market) -> Optional[float]:
    """The cost in [0,1] of buying the chosen side now: YES at the ask, NO at
    (1 - bid). None when that quote is missing."""
    yes_ask = getattr(market, "yes_ask", None)
    yes_bid = getattr(market, "yes_bid", None)
    if direction == "YES":
        return yes_ask if isinstance(yes_ask, (int, float)) else None
    if isinstance(yes_bid, (int, float)):
        return 1.0 - yes_bid
    return None


def _one_sentence(text: str) -> str:
    """Collapse whitespace and trim to a single sentence so a multi-line model
    reason renders as one clean line."""
    flat = " ".join(text.split())
    # Keep through the first sentence-ending punctuation; otherwise return whole.
    for end in (". ", "! ", "? "):
        idx = flat.find(end)
        if idx != -1:
            return flat[: idx + 1].strip()
    return flat
