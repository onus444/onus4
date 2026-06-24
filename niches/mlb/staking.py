"""From a lean to a BET — edge, expected value, and a Kelly-sized stake.

Single responsibility: given the model's probability for the side being bet and the
market's probability for that same side, compute the things that decide whether
it's a good bet and how much to put on it — the edge, the EV per unit, and a
(capped, fractional) Kelly stake. It is pure math; it holds no fetching and no
angle logic. ``attach_staking`` is the thin wiring that reads each angle's market
price from the consensus source and stamps the assessment onto the angle.

Without a market price (e.g. no Odds API key) it simply produces nothing — the
angle stays a directional lean. With one, every angle becomes a priced, +EV-gated,
sized bet.
"""

from __future__ import annotations

import logging

from config import cfg_get

log = logging.getLogger(__name__)


def assess(model_prob: float, market_prob: float, *, kelly_cap: float = 0.25,
           bankroll_units: float = 100.0, min_edge: float = 0.02) -> dict:
    """``{market_prob, edge_vs_market, ev_pct, kelly_fraction, stake_units,
    bet_recommended}`` for the side being bet, or ``{}`` when the inputs can't
    price a bet. ``ev_pct`` and the stake assume a fair (no-vig) price, so they're
    a floor — a real plus-money line only improves them."""
    try:
        m, q = float(model_prob), float(market_prob)
    except (TypeError, ValueError):
        return {}
    if not (0.0 < q < 1.0) or not (0.0 <= m <= 1.0):
        return {}
    b = (1.0 - q) / q                      # fair decimal odds, minus the 1
    edge = m - q
    ev_pct = (m / q) - 1.0                  # EV per unit staked at the fair price
    kelly = ((b * m) - (1.0 - m)) / b if b > 0 else 0.0
    kelly = max(0.0, min(float(kelly_cap), kelly))
    return {
        "market_prob": round(q, 4),
        "edge_vs_market": round(edge, 4),
        "ev_pct": round(ev_pct, 4),
        "kelly_fraction": round(kelly, 4),
        "stake_units": round(kelly * float(bankroll_units), 2),
        "bet_recommended": bool(edge >= min_edge and kelly > 0.0),
    }


def attach_staking(theses, context: dict, config) -> None:
    """Price each angle against the market and stamp the staking assessment onto
    it (in place). No-op for angles without a market line. Best-effort: a pricing
    failure leaves the angle a lean, never raises."""
    consensus = (context or {}).get("mlb_prop_consensus")
    if consensus is None or not hasattr(consensus, "for_player"):
        return
    cap = cfg_get(config, "mlb_kelly_fraction_cap", 0.25)
    bankroll = cfg_get(config, "mlb_bankroll_units", 100.0)
    min_edge = cfg_get(config, "mlb_min_bet_edge", 0.03)
    for t in theses:
        try:
            rec = consensus.for_player(t.player, t.market_type)
        except Exception:  # noqa: BLE001 — one lookup failure ≠ stop pricing
            rec = None
        if not rec or rec.get("prob") is None:
            continue
        # The consensus prob is P(over/event); price the SIDE the angle bets.
        event_p = float(rec["prob"])
        is_yes = str(t.side).upper() == "YES"
        bet = assess(t.model_prob if is_yes else 1.0 - t.model_prob,
                     event_p if is_yes else 1.0 - event_p,
                     kelly_cap=cap, bankroll_units=bankroll, min_edge=min_edge)
        if bet:
            t.evidence.update(bet)
            t.evidence["market_line"] = rec.get("point")
            # Keep the full training-feature vector complete (staking is priced
            # after the angle is built).
            from niches.mlb.angle_features import merge_staking
            merge_staking(t.features, {**bet, "market_line": rec.get("point")})
