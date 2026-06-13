"""Optional Discord reporting via webhook (System Pulse-style embeds).

A plain webhook (requests.post) instead of discord.py: no event loop, no
gateway connection, no extra dependency — fire-and-forget embeds is all a
reporter needs. Cleanly disabled when DISCORD_WEBHOOK_URL is unset, and every
send is wrapped so a Discord outage can never affect trading.
"""

from __future__ import annotations

import logging

import requests

from config import cfg_get

log = logging.getLogger(__name__)

_COLORS = {
    "info": 0x3498DB,
    "good": 0x2ECC71,
    "warn": 0xF39C12,
    "bad": 0xE74C3C,
}


class DiscordReporter:
    def __init__(self, config) -> None:
        self.enabled = cfg_get(config, "discord_enabled", False)
        self.webhook_url = cfg_get(config, "discord_webhook_url", "")
        if self.enabled and not self.webhook_url:
            self.enabled = False

    def _send(self, title: str, fields: dict, color: str = "info") -> None:
        if not self.enabled:
            return
        embed = {
            "title": title,
            "color": _COLORS.get(color, _COLORS["info"]),
            "fields": [
                {"name": str(k), "value": str(v)[:1000], "inline": True}
                for k, v in fields.items()
            ],
        }
        try:
            requests.post(self.webhook_url, json={"embeds": [embed]}, timeout=5)
        except Exception as exc:  # noqa: BLE001 — reporting must never break trading
            log.warning("discord: send failed: %s", exc)

    # ------------------------------------------------------------ events
    def pulse(self, payload: dict) -> None:
        guardian = payload.get("guardian", {})
        self._send("onus4 — System Pulse", {
            "mode": payload.get("mode"),
            "venue": payload.get("venue"),
            "cash": f"${payload.get('cash', 0):.2f}",
            "exposure": f"${payload.get('exposure', 0):.2f}",
            "day P&L": f"${guardian.get('day_pnl', 0):+.2f}",
            "breaker": "TRIPPED" if guardian.get("circuit_breaker_latched")
                       else "armed",
        }, color="warn" if guardian.get("circuit_breaker_latched") else "info")

    def bet_placed(self, intent, order, prediction) -> None:
        self._send("Bet placed", {
            "market": intent.market_id,
            "niche": intent.niche,
            "side": intent.side.value,
            "type": intent.order_type.value,
            "contracts": intent.contracts,
            "stake": f"${intent.stake_usd:.2f}",
            "model p": f"{intent.model_prob:.3f}",
            "implied p": f"{intent.market_implied_prob:.3f}",
            "edge (net)": f"{intent.expected_edge:+.4f}",
            "AI": (prediction.ai_adjustment.rationale[:200]
                   if prediction.ai_adjustment
                   and prediction.ai_adjustment.rationale else "no adjustment"),
        }, color="good")

    def fill(self, fill) -> None:
        self._send("Fill", {
            "market": fill.market_id,
            "side": fill.side.value,
            "qty": fill.quantity,
            "price (yes-eq)": f"{fill.price:.2f}",
            "fee": f"${fill.fee:.2f}",
            "maker": fill.is_maker,
        })

    def settlement(self, market_id: str, outcome_yes: bool) -> None:
        self._send("Market settled", {
            "market": market_id,
            "outcome": "YES" if outcome_yes else "NO",
        }, color="good" if outcome_yes else "warn")
