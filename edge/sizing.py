"""Fractional Kelly sizing with hard caps.

For a binary contract bought at effective cost ``c`` (price + per-contract
fee) that pays $1 with model probability ``p``, full Kelly stake fraction is

    f* = (p - c) / (1 - c)

(derivation: maximize E[log wealth] with win payoff (1-c)/c and loss c per
dollar staked). We then apply a fractional-Kelly multiplier (default 0.25 —
full Kelly is far too aggressive given model error) and hard caps.
"""

from __future__ import annotations

from dataclasses import dataclass

from config import cfg_get


@dataclass
class SizeResult:
    contracts: int
    stake_usd: float
    kelly_fraction_used: float
    full_kelly: float
    capped_by: str = ""     # which limit bound the size, for transparency


def kelly_full(p: float, effective_cost: float) -> float:
    """Full-Kelly fraction of bankroll. Returns 0 if no edge."""
    if effective_cost <= 0.0 or effective_cost >= 1.0:
        return 0.0
    f = (p - effective_cost) / (1.0 - effective_cost)
    return max(0.0, f)


def size_bet(
    p: float,
    price: float,
    per_contract_fee: float,
    bankroll: float,
    config,
    remaining_market_capacity: float | None = None,
) -> SizeResult:
    """Compute contracts to buy.

    `p` is the model probability of the side we're buying paying out, `price`
    the cost per contract for that side (already side-adjusted by the edge
    engine), `per_contract_fee` the smooth fee estimate at that price.
    `remaining_market_capacity` is Guardian's remaining per-market exposure
    headroom in USD (None = unlimited here; Guardian still has final say).
    """
    effective_cost = price + per_contract_fee
    full = kelly_full(p, effective_cost)
    if full <= 0.0 or bankroll <= 0.0:
        return SizeResult(0, 0.0, 0.0, full, capped_by="no_edge")

    frac_mult = cfg_get(config, "kelly_fraction", 0.25)
    max_bet_fraction = cfg_get(config, "max_bet_fraction", 0.02)
    min_bet_usd = cfg_get(config, "min_bet_usd", 1.0)

    frac = full * frac_mult
    capped_by = ""
    if frac > max_bet_fraction:
        frac = max_bet_fraction
        capped_by = "max_bet_fraction"

    stake = frac * bankroll
    if remaining_market_capacity is not None and stake > remaining_market_capacity:
        stake = max(0.0, remaining_market_capacity)
        capped_by = "market_exposure_cap"

    # Floor to whole contracts; epsilon guards float fuzz (49.999.. // 0.5).
    contracts = int(stake / effective_cost + 1e-9) if effective_cost > 0 else 0
    stake = contracts * effective_cost
    if stake < min_bet_usd or contracts <= 0:
        return SizeResult(0, 0.0, frac, full, capped_by="below_min_bet")

    return SizeResult(contracts, round(stake, 2), frac, full, capped_by=capped_by)
