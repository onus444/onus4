"""Kalshi live venue — fully implemented, hard-gated OFF by default.

Defense in depth: even though the orchestrator never routes an order here
without Guardian approval, this class *independently* re-checks the live gate
(config flag AND LIVE_TRADING env var) on every write call and raises
LiveTradingDisabled otherwise. A bug upstream cannot place a real order
through a closed gate.

Auth: Kalshi API v2 uses RSA-PSS request signing. Env:
    KALSHI_API_KEY_ID        — key id from the Kalshi dashboard
    KALSHI_PRIVATE_KEY_PATH  — path to the RSA private key PEM
The `cryptography` package is imported lazily so paper-only installs don't
need it.
"""

from __future__ import annotations

import base64
import datetime
import logging
import os
import time
from typing import Any, Optional

import requests

from config import cfg_get
from venues.base import (
    Balance, Fill, Market, Order, Orderbook, OrderbookLevel, OrderStatus,
    OrderType, Side, Venue,
)

log = logging.getLogger(__name__)


class LiveTradingDisabled(RuntimeError):
    """Raised on any write attempt while the live gate is closed."""


class KalshiVenue(Venue):
    name = "kalshi"

    def __init__(self, config) -> None:
        self.config = config
        self.base_url = cfg_get(
            config, "kalshi_api_base",
            "https://api.elections.kalshi.com/trade-api/v2",
        )
        self._session = requests.Session()
        self._private_key = None

    def is_live(self) -> bool:
        return True

    # ------------------------------------------------------------- gate
    def _assert_live_enabled(self) -> None:
        cfg_ok = cfg_get(self.config, "live_trading_enabled", False)
        env_ok = getattr(self.config, "live_trading_env", False)
        if not (cfg_ok and env_ok):
            raise LiveTradingDisabled(
                "Kalshi write blocked: live trading requires BOTH "
                "config.live_trading_enabled=True AND env LIVE_TRADING=true. "
                f"(config={cfg_ok}, env={env_ok}) See README 'Going Live'."
            )

    # ------------------------------------------------------------- auth
    def _load_key(self):
        if self._private_key is None:
            from cryptography.hazmat.primitives import serialization
            path = os.environ.get("KALSHI_PRIVATE_KEY_PATH", "")
            if not path:
                raise RuntimeError("KALSHI_PRIVATE_KEY_PATH not set")
            with open(path, "rb") as fh:
                self._private_key = serialization.load_pem_private_key(
                    fh.read(), password=None
                )
        return self._private_key

    def _auth_headers(self, method: str, path: str) -> dict:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        key_id = os.environ.get("KALSHI_API_KEY_ID", "")
        if not key_id:
            raise RuntimeError("KALSHI_API_KEY_ID not set")
        ts = str(int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000))
        # Signature payload is timestamp + method + path (path without query).
        msg = f"{ts}{method.upper()}{path}".encode()
        signature = self._load_key().sign(
            msg,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                        salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
        return {
            "KALSHI-ACCESS-KEY": key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode(),
        }

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 json_body: dict | None = None, auth: bool = True) -> Any:
        # `path` must include the API prefix for signing, e.g.
        # /trade-api/v2/portfolio/orders
        prefix = "/trade-api/v2"
        url = self.base_url.split("/trade-api")[0] + prefix + path
        headers = self._auth_headers(method, prefix + path) if auth else {}
        resp = self._session.request(method, url, params=params,
                                     json=json_body, headers=headers,
                                     timeout=15)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    # ------------------------------------------------------------- reads
    def get_markets(self, niche_hint: str = "") -> list[Market]:
        data = self._request("GET", "/markets",
                             params={"status": "open", "limit": 200},
                             auth=False)
        out = []
        for m in data.get("markets", []):
            out.append(Market(
                market_id=m.get("ticker", ""),
                venue=self.name,
                title=m.get("title", ""),
                niche_hint=m.get("category", ""),
                yes_bid=_cents(m.get("yes_bid")),
                yes_ask=_cents(m.get("yes_ask")),
                volume=m.get("volume", 0),
                open_interest=m.get("open_interest", 0),
                raw=m,
            ))
        return out

    def get_orderbook(self, market_id: str) -> Orderbook:
        data = self._request("GET", f"/markets/{market_id}/orderbook", auth=False)
        ob = data.get("orderbook", {}) or {}
        yes_bids = sorted(
            (OrderbookLevel(_cents(p), q) for p, q in (ob.get("yes") or [])),
            key=lambda l: -l.price,
        )
        yes_asks = sorted(
            (OrderbookLevel(round(1.0 - _cents(p), 4), q)
             for p, q in (ob.get("no") or [])),
            key=lambda l: l.price,
        )
        return Orderbook(market_id=market_id, yes_bids=yes_bids, yes_asks=yes_asks)

    def get_balance(self) -> Balance:
        data = self._request("GET", "/portfolio/balance")
        return Balance(cash=data.get("balance", 0) / 100.0)

    def get_fills(self, since: float = 0.0) -> list[Fill]:
        data = self._request("GET", "/portfolio/fills", params={"limit": 200})
        out = []
        for f in data.get("fills", []):
            ts = _parse_ts(f.get("created_time"))
            if ts < since:
                continue
            side = Side.YES if f.get("side") == "yes" else Side.NO
            price = _cents(f.get("yes_price"))
            out.append(Fill(
                order_id=f.get("order_id", ""),
                market_id=f.get("ticker", ""),
                side=side,
                quantity=f.get("count", 0),
                price=price if price is not None else 0.0,
                fee=0.0,    # Kalshi reports fees at settlement granularity
                is_maker=bool(f.get("is_taker") is False),
                filled_at=ts,
                venue=self.name,
            ))
        return out

    # ------------------------------------------------------------- writes
    def place_order(self, order: Order) -> Order:
        self._assert_live_enabled()
        body = {
            "ticker": order.market_id,
            "client_order_id": order.order_id,
            "action": "buy",
            "side": order.side.value,
            "count": order.quantity,
            "type": "limit" if order.order_type == OrderType.LIMIT else "market",
        }
        if order.order_type == OrderType.LIMIT:
            # Kalshi wants the price of the side being bought, in cents.
            yes_cents = int(round(order.limit_price * 100))
            if order.side == Side.YES:
                body["yes_price"] = yes_cents
            else:
                body["no_price"] = 100 - yes_cents
        log.warning("kalshi: PLACING LIVE ORDER %s", body)
        data = self._request("POST", "/portfolio/orders", json_body=body)
        placed = data.get("order", {})
        order.venue = self.name
        order.status = _map_status(placed.get("status", ""))
        return order

    def cancel(self, order_id: str) -> bool:
        self._assert_live_enabled()
        try:
            self._request("DELETE", f"/portfolio/orders/{order_id}")
            return True
        except requests.HTTPError as exc:
            log.warning("kalshi: cancel %s failed: %s", order_id, exc)
            return False


def _cents(v) -> Optional[float]:
    if v is None:
        return None
    return round(float(v) / 100.0, 4)


def _parse_ts(raw) -> float:
    if not raw:
        return time.time()
    try:
        return datetime.datetime.fromisoformat(
            str(raw).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def _map_status(status: str) -> OrderStatus:
    return {
        "resting": OrderStatus.OPEN,
        "executed": OrderStatus.FILLED,
        "canceled": OrderStatus.CANCELED,
        "pending": OrderStatus.PENDING,
    }.get(status, OrderStatus.PENDING)
