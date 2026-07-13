"""Presentation verdicts every props sport shares — strength + market read.

Single responsibility: the two tiny, pure rules that turn an angle's staking
evidence into its public verdicts: ``recommendation_tier`` ('strong' only when
the model is convincing AND the market doesn't fade it) and ``market_verdict``
('+EV' / '-EV' / 'fair'). Moved here from the MLB thesis module because they
read only the evidence stamp — nothing sport-shaped.
"""

from __future__ import annotations


def recommendation_tier(convincing: bool, evidence: dict) -> str:
    """The market-aware presentation tier for an angle: ``"strong"`` or
    ``"lean"``. A model that isn't convincing is always a lean. A convincing
    model is ``strong`` only when the market agrees — no price to check, OR a
    price exists and the angle cleared the +EV bar (``bet_recommended``). A
    convincing model the market prices ``-EV`` is demoted, so a fundamentally
    unprofitable lean is never surfaced as a strong play."""
    if not convincing:
        return "lean"
    ev = evidence or {}
    if ev.get("market_prob") is None:
        return "strong"
    return "strong" if ev.get("bet_recommended") else "lean"


def market_verdict(evidence: dict) -> str | None:
    """A one-word read of how the angle prices against the market: ``"+EV"`` /
    ``"-EV"`` / ``"fair"`` when a line exists, else None."""
    ev = evidence or {}
    if ev.get("market_prob") is None:
        return None
    edge = ev.get("edge_vs_market")
    if edge is None:
        return None
    if edge > 0.0:
        return "+EV"
    if edge < 0.0:
        return "-EV"
    return "fair"
