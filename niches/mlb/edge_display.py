"""Edge-vs-market display math for prop cards.

Single responsibility: from a model probability, the chosen side, and the market
price, compute the operator-facing trio — the market's implied probability, the
net edge (model minus implied, on the chosen side), and that edge in basis
points. Pure arithmetic: no I/O, no niche state, no decision logic. The board /
dashboard reader calls this so an operator sees WHY a prop is bettable.
"""

from __future__ import annotations

from typing import Optional


def implied_from_prices(yes_bid, yes_ask) -> Optional[float]:
    """The market's implied YES probability from Kalshi cent prices (0-100).

    Uses the bid/ask midpoint when both are present, else whichever side exists.
    None when neither is available."""
    bid = _cents(yes_bid)
    ask = _cents(yes_ask)
    if bid is not None and ask is not None:
        return round((bid + ask) / 200.0, 4)
    if ask is not None:
        return round(ask / 100.0, 4)
    if bid is not None:
        return round(bid / 100.0, 4)
    return None


def compute_edge(model_prob, implied_prob,
                 direction: Optional[str] = None) -> dict:
    """``{implied_prob, model_prob, net_edge, edge_bps, side}`` for a prop card.

    ``net_edge`` is the model's advantage on the side actually being taken: for a
    YES lean it's ``model - implied``; for a NO lean it's
    ``(1-model) - (1-implied) = implied - model``. ``{}`` when either probability
    is missing so the card simply omits the edge row."""
    mp = _prob(model_prob)
    ip = _prob(implied_prob)
    if mp is None or ip is None:
        return {}
    side = (direction or "").upper()
    if side == "NO":
        net = ip - mp
    else:
        side = side or "YES"
        net = mp - ip
    return {
        "implied_prob": round(ip, 4),
        "model_prob": round(mp, 4),
        "net_edge": round(net, 4),
        "edge_bps": int(round(net * 10000)),
        "side": side,
    }


def edge_from_prices(model_prob, direction, yes_bid, yes_ask) -> dict:
    """Convenience: implied prob from raw prices, then the edge trio. ``{}`` when
    the market has no usable price."""
    implied = implied_from_prices(yes_bid, yes_ask)
    if implied is None:
        return {}
    return compute_edge(model_prob, implied, direction)


def _cents(value) -> Optional[float]:
    """A tradeable Kalshi cent price (strictly between 0 and 100), else None.
    0 and 100 are settled/untradeable extremes, not a live two-sided quote."""
    try:
        c = float(value)
    except (TypeError, ValueError):
        return None
    return c if 0 < c < 100 else None


def _prob(value) -> Optional[float]:
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None
    if p < 0.0 or p > 1.0:
        return None
    return p
