"""Edge engine: model probability vs market price → fee-aware EV → bet intent.

The single most important invariant in onus4: a BetIntent is emitted only when
expected value NET of fees clears the half-spread cost plus a configurable
cushion. Everything else is refused with an explicit, logged reason — refusals
are data, and the calibration layer uses them to check whether we're leaving
real edge on the table or correctly dodging traps.

Side convention: probabilities and book prices are YES-side. Buying NO at YES
price b costs (1 - b) and pays out with probability (1 - p).

EV per contract (before sizing):
    buy YES taker at ask a:   EV = p - a - fee(a)
    buy NO  taker at bid b:   EV = (1-p) - (1-b) - fee(1-b) = b - p - fee(1-b)
    buy YES maker at bid b:   EV if filled = p - b - maker_fee(b)
    buy NO  maker at ask a:   EV if filled = a - p - maker_fee(1-a)

Maker EVs are conditional on a fill, and maker fills are adversely selected
(you get filled more when the price is moving against you). We don't try to
model that here — instead the paper venue penalizes maker fills realistically
and the cushion absorbs the rest.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from config import cfg_get
from edge.fees import fees_for
from edge.sizing import size_bet, SizeResult
from engine.prediction import Prediction
from venues.base import Market, Side, OrderType


@dataclass
class BetIntent:
    intent_id: str
    prediction_id: str
    niche: str
    market_id: str
    venue: str
    side: Side
    order_type: OrderType               # LIMIT = maker, MARKET = taker
    limit_price: Optional[float]        # YES-equivalent price
    contracts: int
    stake_usd: float
    model_prob: float                   # prob of OUR side paying out
    market_implied_prob: float          # what we pay per contract (incl. side flip)
    expected_value_per_contract: float  # net of smooth fees
    expected_edge: float                # same thing, kept for ledger clarity
    fee_per_contract: float
    sizing: SizeResult
    created_at: float = field(default_factory=time.time)


@dataclass
class EdgeDecision:
    """Outcome of evaluating one prediction against one market."""

    market_id: str
    prediction_id: str
    accepted: bool
    intent: Optional[BetIntent] = None
    reject_reason: str = ""
    detail: dict = field(default_factory=dict)


class EdgeEngine:
    def __init__(self, config) -> None:
        self.config = config

    def evaluate(
        self,
        prediction: Prediction,
        market: Market,
        bankroll: float,
        remaining_market_capacity: float | None = None,
    ) -> EdgeDecision:
        p = prediction.final_prob
        bid, ask = market.yes_bid, market.yes_ask

        # S4: a model that declined to differentiate (no per-map CS2 model, etc.)
        # is refused with an explicit reason — never the misleading "no_quotes",
        # which is wrong on these markets and would skew the rejection stats.
        decline_reason = getattr(prediction, "decline_reason", None)
        if decline_reason:
            return self._reject(market, prediction, f"declined_{decline_reason}",
                                {"decline_reason": decline_reason})

        if bid is None or ask is None:
            return self._reject(market, prediction, "no_quotes")
        if not (0.0 < bid < 1.0 and 0.0 < ask <= 1.0) or ask < bid:
            return self._reject(market, prediction, "bad_quotes",
                                {"bid": bid, "ask": ask})

        max_spread = cfg_get(self.config, "max_spread", 0.10)
        spread = ask - bid
        if spread > max_spread:
            return self._reject(market, prediction, "spread_too_wide",
                                {"spread": spread, "max": max_spread})

        fees = fees_for(market.venue)
        cushion = cfg_get(self.config, "edge_cushion", 0.02)
        band_lo = cfg_get(self.config, "coinflip_band_low", 0.40)
        band_hi = cfg_get(self.config, "coinflip_band_high", 0.60)
        extra_coinflip = cfg_get(self.config, "coinflip_extra_cushion", 0.02)
        prefer_maker = cfg_get(self.config, "prefer_maker", True)
        taker_extra = cfg_get(self.config, "taker_min_extra_edge", 0.02)

        # Candidate executions: (side, is_maker, our_cost, win_prob, yes_price)
        # our_cost = $/contract for our side; yes_price = where the order sits
        # on the YES book (what Order.limit_price means).
        candidates = []
        # Taker buy YES at the ask
        candidates.append((Side.YES, False, ask, p, ask))
        # Taker buy NO at (1 - bid)
        candidates.append((Side.NO, False, 1.0 - bid, 1.0 - p, bid))
        # Maker buy YES joining the bid
        candidates.append((Side.YES, True, bid, p, bid))
        # Maker buy NO joining the ask (i.e. offering YES) — costs (1 - ask)
        candidates.append((Side.NO, True, 1.0 - ask, 1.0 - p, ask))

        evaluated: list[dict] = []
        for side, is_maker, cost, win_prob, yes_price in candidates:
            if not (0.0 < cost < 1.0):
                continue
            fee = fees.per_contract(cost, is_maker=is_maker)
            ev = win_prob - cost - fee

            in_band = band_lo <= yes_price <= band_hi
            required = cushion
            ok = False
            if in_band and not is_maker:
                # Hard rule 3b: never take liquidity in the contested
                # near-50c zone — fees peak there and the market is
                # sharpest there.
                reason = "coinflip_taker_trap"
                required = None
            else:
                if in_band:
                    required += extra_coinflip
                if not is_maker:
                    required += taker_extra
                ok = ev >= required
                reason = "" if ok else "edge_below_cushion"
            evaluated.append({
                "side": side, "is_maker": is_maker, "cost": cost,
                "win_prob": win_prob, "yes_price": yes_price,
                "gross_edge": win_prob - cost, "fee": fee, "net_edge": ev,
                "required": required, "in_band": in_band,
                "viable": ok, "reason": reason,
            })

        def fee_math(chosen: dict | None) -> dict:
            # Full breakdown of the actual EV math, attached to every
            # decision so the reporter renders exact values (never
            # recomputed approximations) in the prediction embed.
            return {
                "venue": market.venue,
                "model_prob": p,
                "yes_bid": bid, "yes_ask": ask, "spread": spread,
                "cushion": cushion,
                "coinflip_extra": extra_coinflip,
                "taker_extra": taker_extra,
                "band": [band_lo, band_hi],
                "prefer_maker": prefer_maker,
                "chosen": self._export_candidate(chosen),
                "candidates": [self._export_candidate(c) for c in evaluated],
            }

        viable = [c for c in evaluated if c["viable"]]
        if not viable:
            best = max(evaluated, key=lambda c: c["net_edge"], default=None)
            return self._reject(
                market, prediction,
                best["reason"] if best and best["reason"] else "edge_below_cushion",
                {"best_ev": round(best["net_edge"], 4) if best else None,
                 "model_prob": p,
                 "fee_math": fee_math(best)},
            )

        # Among viable executions prefer maker (cheaper fees, earns the
        # spread), unless config says otherwise; break ties on EV.
        viable.sort(key=lambda c: (c["is_maker"] == prefer_maker, c["net_edge"]),
                    reverse=True)
        chosen = viable[0]
        side, is_maker = chosen["side"], chosen["is_maker"]
        ev, fee = chosen["net_edge"], chosen["fee"]
        cost, yes_price = chosen["cost"], chosen["yes_price"]

        sizing = size_bet(
            p=p if side == Side.YES else 1.0 - p,
            price=cost,
            per_contract_fee=fee,
            bankroll=bankroll,
            config=self.config,
            remaining_market_capacity=remaining_market_capacity,
        )
        if sizing.contracts <= 0:
            return self._reject(market, prediction, "sized_to_zero",
                                {"capped_by": sizing.capped_by, "ev": ev,
                                 "fee_math": fee_math(chosen)})

        intent = BetIntent(
            intent_id=uuid.uuid4().hex,
            prediction_id=prediction.prediction_id,
            niche=prediction.niche,
            market_id=market.market_id,
            venue=market.venue,
            side=side,
            order_type=OrderType.LIMIT if is_maker else OrderType.MARKET,
            limit_price=yes_price if is_maker else None,
            contracts=sizing.contracts,
            stake_usd=sizing.stake_usd,
            model_prob=p if side == Side.YES else 1.0 - p,
            market_implied_prob=cost,
            expected_value_per_contract=round(ev, 5),
            expected_edge=round(ev, 5),
            fee_per_contract=round(fee, 5),
            sizing=sizing,
        )
        return EdgeDecision(market.market_id, prediction.prediction_id,
                            accepted=True, intent=intent,
                            detail={"fee_math": fee_math(chosen)})

    @staticmethod
    def _export_candidate(c: dict | None) -> dict | None:
        """JSON-safe copy of one evaluated execution candidate."""
        if c is None:
            return None
        out = dict(c)
        out["side"] = c["side"].value
        return out

    @staticmethod
    def _reject(market: Market, prediction: Prediction, reason: str,
                detail: dict | None = None) -> EdgeDecision:
        return EdgeDecision(
            market_id=market.market_id,
            prediction_id=prediction.prediction_id,
            accepted=False,
            reject_reason=reason,
            detail=detail or {},
        )
