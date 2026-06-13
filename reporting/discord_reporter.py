"""Discord reporting: per-niche channels, rate-limited webhook clients, and
fee-transparent embeds.

Architecture
------------
* One ``_WebhookClient`` per unique webhook URL. Each owns a bounded message
  queue drained by a daemon thread behind a sliding-window rate limiter
  (Discord allows ~30 messages/minute per webhook). The trading loop only
  ever enqueues — it never blocks on Discord and a Discord outage can never
  affect trading.
* Routing is by niche name: each niche posts to its own channel
  (``DISCORD_WEBHOOK_{NICHE}``); system events (Guardian, pulse, AI
  human-action suggestions) go to ``DISCORD_SYSTEM_WEBHOOK``. A niche with
  no webhook of its own falls back to the system channel with a niche label
  — messages are never silently dropped.
* Queue overflow drops the OLDEST non-critical message (pulse, scan
  summaries) with a logged warning; bets, fills, and settlements are never
  dropped. Guardian events bypass the queue entirely and post synchronously.
* The prediction embed renders the edge engine's actual fee math (attached
  to every EdgeDecision as ``detail["fee_math"]``) — exact values from
  fees.py, never recomputed approximations.

A plain webhook (requests.post) instead of discord.py: no event loop, no
gateway connection, no extra dependency — embeds are all a reporter needs.
"""

from __future__ import annotations

import logging
import threading
import time

import requests

from config import cfg_get

log = logging.getLogger(__name__)

# Embed colors (decimal RGB).
GOOD = 0x2ECC71     # bets, profitable settlements
WARN = 0xF39C12     # breaker tripped, break-even
BAD = 0xE74C3C      # losses, guardian events
INFO = 0x3498DB     # pulse, scan summaries
EDGE = 0x9B59B6     # edge/fee math (passes)
AI = 0x1ABC9C       # AI events

_RULE = "─" * 30


def _ts_utc(t: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(t))


def _rel_time(t: float | None) -> str:
    """'Jun 14 18:00 UTC (in 2h 14m)' for an epoch timestamp."""
    if not t:
        return "unknown"
    stamp = time.strftime("%b %d %H:%M UTC", time.gmtime(t))
    delta = t - time.time()
    sign = "in " if delta >= 0 else ""
    suffix = "" if delta >= 0 else " ago"
    delta = abs(delta)
    if delta >= 86400:
        rel = f"{delta / 86400:.1f}d"
    elif delta >= 3600:
        rel = f"{int(delta // 3600)}h {int(delta % 3600 // 60)}m"
    else:
        rel = f"{int(delta // 60)}m"
    return f"{stamp} ({sign}{rel}{suffix})"


class _WebhookClient:
    """One webhook URL: sliding-window rate limiter + bounded queue +
    daemon drain thread."""

    def __init__(self, url: str, max_queue: int = 50, rate_limit: int = 30,
                 window_seconds: float = 60.0, autostart: bool = True) -> None:
        self.url = url
        self.max_queue = max_queue
        self.rate_limit = rate_limit
        self.window_seconds = window_seconds
        self._queue: list[tuple[dict, bool]] = []   # (payload, critical)
        self._sent_at: list[float] = []             # monotonic send times
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        if autostart:
            self._thread = threading.Thread(
                target=self._drain_loop, daemon=True,
                name=f"discord-webhook-{abs(hash(url)) % 10000}")
            self._thread.start()

    # ----------------------------------------------------------- public
    def enqueue(self, payload: dict, critical: bool = False) -> None:
        with self._cv:
            if len(self._queue) >= self.max_queue:
                idx = next((i for i, (_p, crit) in enumerate(self._queue)
                            if not crit), None)
                if idx is not None:
                    log.warning("discord: queue full (%d) — dropping oldest "
                                "non-critical message", self.max_queue)
                    self._queue.pop(idx)
                else:
                    # Every queued message is critical (bets/settlements):
                    # exceed the bound rather than drop one. Only reachable
                    # when Discord is down during heavy bet flow.
                    log.warning("discord: queue over bound (%d) with only "
                                "critical messages — keeping all",
                                len(self._queue))
            self._queue.append((payload, critical))
            self._cv.notify()

    def send_now(self, payload: dict) -> None:
        """Bypass the queue and rate limiter (Guardian events). Synchronous;
        still records the send so the rate window stays accurate."""
        self._post(payload)

    # ---------------------------------------------------------- internal
    def _seconds_until_slot(self) -> float:
        """0.0 when a rate slot is free, else seconds until one frees up.
        Caller must hold the condition lock."""
        now = time.monotonic()
        self._sent_at = [t for t in self._sent_at
                         if now - t < self.window_seconds]
        if len(self._sent_at) < self.rate_limit:
            return 0.0
        return self._sent_at[0] + self.window_seconds - now

    def drain_pending(self) -> int:
        """Synchronously send everything queued that fits in the current
        rate window. The daemon thread does this continuously; exposed for
        tests and deterministic flushing."""
        sent = 0
        while True:
            with self._cv:
                if not self._queue or self._seconds_until_slot() > 0:
                    return sent
                payload, _ = self._queue.pop(0)
            self._post(payload)
            sent += 1

    def _drain_loop(self) -> None:
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait()
                delay = self._seconds_until_slot()
                payload = None if delay > 0 else self._queue.pop(0)[0]
            if payload is None:
                time.sleep(min(delay, 1.0))
                continue
            self._post(payload)

    def _post(self, payload: dict) -> None:
        try:
            resp = requests.post(self.url, json=payload, timeout=10)
            if resp.status_code == 429:
                log.warning("discord: 429 from webhook — our limiter and "
                            "Discord's disagree; backing off via window")
        except Exception as exc:  # noqa: BLE001 — reporting must never break trading
            log.warning("discord: send failed: %s", exc)
        with self._cv:
            self._sent_at.append(time.monotonic())


class DiscordReporter:
    # Tests flip this off to drain queues deterministically (no daemon
    # threads); production always runs with background draining.
    _autostart = True

    def __init__(self, config) -> None:
        self.config = config
        self.enabled = cfg_get(config, "discord_enabled", False)
        self.system_webhook = (cfg_get(config, "discord_system_webhook", "")
                               or cfg_get(config, "discord_webhook_url", ""))
        self.niche_webhooks: dict = dict(
            cfg_get(config, "discord_niche_webhooks", {}) or {})
        self.queue_max = cfg_get(config, "discord_queue_max_size", 50)
        self._clients: dict[str, _WebhookClient] = {}
        self._clients_lock = threading.Lock()
        if self.enabled and not (self.system_webhook or self.niche_webhooks):
            self.enabled = False

    # ------------------------------------------------------------ routing
    def _client(self, url: str) -> _WebhookClient:
        with self._clients_lock:
            client = self._clients.get(url)
            if client is None:
                client = _WebhookClient(url, max_queue=self.queue_max,
                                        autostart=self._autostart)
                self._clients[url] = client
            return client

    def send_to_niche(self, niche_name: str, embed: dict,
                      critical: bool = False) -> None:
        """Route to the niche's webhook, or fall back to the system webhook
        with a niche label. Never silently drops."""
        if not self.enabled:
            return
        url = self.niche_webhooks.get(niche_name, "")
        if not url:
            url = self.system_webhook
            embed = dict(embed)
            embed["title"] = f"[{niche_name}] {embed.get('title', '')}"
        if not url:
            log.warning("discord: no webhook for niche %r and no system "
                        "webhook — message not sent: %s",
                        niche_name, embed.get("title"))
            return
        self._client(url).enqueue({"embeds": [embed]}, critical=critical)

    def send_to_system(self, embed: dict, critical: bool = False,
                       immediate: bool = False) -> None:
        if not self.enabled:
            return
        url = self.system_webhook or next(iter(self.niche_webhooks.values()), "")
        if not url:
            log.warning("discord: no system webhook — message not sent: %s",
                        embed.get("title"))
            return
        client = self._client(url)
        payload = {"embeds": [embed]}
        if immediate:
            client.send_now(payload)
        else:
            client.enqueue(payload, critical=critical)

    # ------------------------------------------------------- embed helpers
    @staticmethod
    def _embed(title: str, fields: list[tuple[str, str, bool]], color: int,
               footer_niche: str = "system", description: str = "") -> dict:
        embed = {
            "title": str(title)[:256],
            "color": color,
            "fields": [
                {"name": str(name)[:256], "value": str(value)[:1024] or "—",
                 "inline": bool(inline)}
                for name, value, inline in fields
            ][:25],
            "footer": {"text": f"onus4 • {footer_niche} • {_ts_utc()}"},
        }
        if description:
            embed["description"] = str(description)[:4000]
        return embed

    # The fee math block: the highest-fidelity element in the system's UI.
    # Rendered ONLY from the edge engine's attached breakdown so every number
    # is exactly what the EV gate computed (fees from fees.per_contract).
    @staticmethod
    def _fee_math_block(decision) -> str:
        detail = getattr(decision, "detail", {}) or {}
        fm = detail.get("fee_math")
        if not fm or not fm.get("chosen"):
            reason = getattr(decision, "reject_reason", "") or "no analysis"
            return f"```\nno executable quote analysis — {reason}\n```"

        chosen = fm["chosen"]
        side = chosen["side"].upper()
        cost = chosen["cost"]
        exec_kind = "MAKER" if chosen["is_maker"] else "TAKER"

        def fee_line(label: str, cand: dict | None, chosen_flag: bool) -> str:
            if cand is None:
                return f"{label:<13} n/a"
            # Recover the venue rate from the actual fee so the displayed
            # formula always multiplies back to the exact fee value.
            c = cand["cost"]
            base = c * (1.0 - c)
            rate = cand["fee"] / base if base > 0 else 0.0
            line = (f"{label:<13}−{cand['fee']:.4f}  "
                    f"({rate:.4f} × {c:.3f} × {1 - c:.3f})")
            if chosen_flag:
                line += "  ← chosen"
            elif cand.get("reason") == "coinflip_taker_trap":
                line += "  [refused: coinflip band]"
            return line

        same_side = [c for c in fm["candidates"] if c["side"] == chosen["side"]]
        maker = next((c for c in same_side if c["is_maker"]), None)
        taker = next((c for c in same_side if not c["is_maker"]), None)

        # Required-edge composition for the chosen execution.
        req_parts = [f"cushion {fm['cushion']:.4f}"]
        if chosen.get("in_band") and chosen["is_maker"] and fm.get("coinflip_extra"):
            req_parts.append(f"coinflip extra {fm['coinflip_extra']:.4f}")
        if not chosen["is_maker"] and fm.get("taker_extra"):
            req_parts.append(f"taker extra {fm['taker_extra']:.4f}")
        required = chosen.get("required")

        spread = fm.get("spread") or 0.0
        lines = [
            f"Model P(win): {chosen['win_prob']:.3f}   ({side} side)",
            f"Exec price:   {cost:.3f}   ({exec_kind}"
            + (" — rests on book)" if chosen["is_maker"] else " — crosses spread)"),
            f"Gross edge:  {chosen['gross_edge']:+.4f}  "
            f"(model {chosen['win_prob']:.3f} − cost {cost:.3f})",
            fee_line("Maker fee:", maker, chosen["is_maker"]),
            fee_line("Taker fee:", taker, not chosen["is_maker"]),
            f"Half-spread:  {spread / 2:.4f}  "
            f"(spread {spread:.3f} / 2 — paid via exec price)",
            _RULE,
            f"Net edge:    {chosen['net_edge']:+.4f}  (gross − "
            f"{exec_kind.lower()} fee)",
        ]
        if required is not None:
            lines.append(f"Required:     {required:.4f}  ({' + '.join(req_parts)})")
            if decision.accepted:
                lines.append(f"✅ BET — net {chosen['net_edge']:+.4f} "
                             f"≥ required {required:.4f}")
            else:
                lines.append(f"⛔ PASS — net {chosen['net_edge']:+.4f} "
                             f"< required {required:.4f} "
                             f"({decision.reject_reason})")
        else:
            lines.append(f"⛔ PASS — {chosen.get('reason') or decision.reject_reason}"
                         " (taker refused in 0.40–0.60 band)")
        return "```\n" + "\n".join(lines) + "\n```"

    # ============================================================ events
    def pulse(self, payload: dict) -> None:
        """System channel, hourly. Full system status."""
        guardian = payload.get("guardian", {})
        tripped = guardian.get("circuit_breaker_latched")
        last_scans = payload.get("last_scans", {})
        scans = "\n".join(
            f"{n}: {_ts_utc(t) if t else 'never'}"
            for n, t in sorted(last_scans.items())
        ) or "no scans yet"
        fields = [
            ("Mode", str(payload.get("mode", "?")), True),
            ("Venue", str(payload.get("venue", "?")), True),
            ("Cash", f"${payload.get('cash', 0):.2f}", True),
            ("Exposure", f"${payload.get('exposure', 0):.2f}", True),
            ("Day P&L", f"${guardian.get('day_pnl', 0):+.2f}", True),
            ("Week P&L", f"${guardian.get('week_pnl', 0):+.2f}", True),
            ("Guardian", "kill switch ACTIVE" if guardian.get("kill_switch")
             else "nominal", True),
            ("Circuit breaker",
             f"TRIPPED ({guardian.get('tripped_reason', '')})" if tripped
             else "armed", True),
            ("Active niches", ", ".join(payload.get("niches", [])) or "none", True),
            ("Last scan per niche", scans, False),
        ]
        self.send_to_system(self._embed("onus4 — System Pulse", fields,
                                        WARN if tripped else INFO))

    def niche_scan_complete(self, niche: str, stats: dict) -> None:
        """Niche channel, after every scan. One compact embed."""
        if not cfg_get(self.config, "report_scan_summary", True):
            return
        rejections: dict = stats.get("rejections", {}) or {}
        passes = sum(rejections.values())
        top = max(rejections.items(), key=lambda kv: kv[1])[0] if rejections else "—"
        fields = [
            ("Markets", str(stats.get("markets", 0)), True),
            ("Predictions", str(stats.get("predictions", 0)), True),
            ("Bets", str(stats.get("orders", 0)), True),
            ("Passes", f"{passes} (top: {top})", True),
            ("Balance", f"${stats.get('balance', 0):.2f}", True),
            ("Niche exposure", f"${stats.get('niche_exposure', 0):.2f}", True),
        ]
        self.send_to_niche(niche, self._embed(
            f"🔍 {niche} scan complete", fields, INFO, footer_niche=niche))

    def prediction_made(self, niche: str, prediction, market, decision) -> None:
        """Niche channel, EVERY prediction (bet or pass) — the main
        visibility event, fee math front and center."""
        if not cfg_get(self.config, "report_all_predictions", True):
            return
        accepted = bool(getattr(decision, "accepted", False))
        bid = market.yes_bid
        ask = market.yes_ask
        price = (f"{bid:.2f} bid / {ask:.2f} ask (YES)"
                 if bid is not None and ask is not None else "no quotes")
        implied = f"{market.mid:.3f}" if market.mid is not None else "—"

        fields = [
            ("Market", market.title, True),
            ("Event", market.niche_hint or market.venue, True),
            ("Time", _rel_time(market.close_time), True),
            ("Model P(YES)", f"{prediction.final_prob:.3f}", True),
            ("Market price", price, True),
            ("Implied prob", implied, True),
            ("Fee math", self._fee_math_block(decision), False),
        ]
        fields.extend(self._decision_fields(decision))
        adj = prediction.ai_adjustment
        if adj is not None and not adj.error:
            delta = prediction.final_prob - prediction.quant_prob
            note = "no change" if abs(delta) < 1e-9 else \
                (adj.rationale[:80] or "adjusted")
            fields.append(("AI adjustment", f"{delta:+.3f} ({note})", True))
            fields.append(("AI sources",
                           ", ".join(adj.sources_queried) or "none", True))

        title = f"🎯 {niche.capitalize()} Prediction — {market.title}"
        self.send_to_niche(niche, self._embed(
            title, fields, GOOD if accepted else EDGE, footer_niche=niche),
            critical=True)

    def _decision_fields(self, decision) -> list[tuple[str, str, bool]]:
        fm = (getattr(decision, "detail", {}) or {}).get("fee_math") or {}
        chosen = fm.get("chosen") or {}
        kelly = cfg_get(self.config, "kelly_fraction", 0.25)
        if decision.accepted and decision.intent is not None:
            intent = decision.intent
            is_maker = bool(chosen.get("is_maker"))
            # Same number the fee math block shows (un-rounded), not the
            # 5-decimal ledger rounding — one embed, one net edge.
            net = chosen.get("net_edge", intent.expected_edge)
            limit = (f"{intent.limit_price:.2f} YES ({intent.side.value.upper()} "
                     "side, resting)" if intent.limit_price is not None
                     else "market (taker)")
            return [
                ("Decision",
                 f"✅ BET — net edge {net:+.4f}, "
                 f"{'MAKER' if is_maker else 'TAKER'} order", True),
                ("Stake",
                 f"${intent.stake_usd:.2f} ({kelly:.0%} Kelly, "
                 f"{intent.contracts} contracts"
                 + (f", capped by {intent.sizing.capped_by}"
                    if intent.sizing.capped_by else "") + ")", True),
                ("Limit price", limit, True),
            ]
        required = chosen.get("required")
        net = chosen.get("net_edge")
        if net is not None and required is not None:
            why = f"net edge {net:+.4f} < required {required:.4f}"
        else:
            why = decision.reject_reason
        prefer_maker = fm.get("prefer_maker", True)
        would_be = "MAKER" if chosen.get("is_maker") else "TAKER"
        return [
            ("Decision", f"⛔ PASS — {why}", True),
            ("Order type",
             f"Would be {would_be} (prefer_maker={str(prefer_maker).lower()})"
             if chosen else "—", True),
            ("Kelly stake", "n/a (no viable edge)", True),
        ]

    def bet_placed(self, niche: str, intent, order, prediction) -> None:
        """Niche channel: order accepted by the venue."""
        is_maker = intent.limit_price is not None
        fields = [
            ("Market", intent.market_id, True),
            ("Side", intent.side.value.upper(), True),
            ("Contracts", str(intent.contracts), True),
            ("Stake", f"${intent.stake_usd:.2f}", True),
            ("Order type", intent.order_type.value.upper()
             + (" (maker)" if is_maker else " (taker)"), True),
        ]
        if is_maker:
            fields.append(("Limit price", f"{intent.limit_price:.2f} YES", True))
            fields.append(("Fill estimate", self._maker_fill_estimate(), True))
        fields.append(("Net edge", f"{intent.expected_edge:+.4f}", True))
        self.send_to_niche(niche, self._embed(
            "💰 Bet placed", fields, GOOD, footer_niche=niche), critical=True)

    def _maker_fill_estimate(self) -> str:
        # Paper fill model: P(fill)/tick → expected ticks = 1/p, one tick per
        # scan. Honest for paper; live maker fills have no clean estimate.
        p = cfg_get(self.config, "paper_maker_fill_prob", 0.35)
        interval = cfg_get(self.config, "scan_interval_seconds", 300)
        if p <= 0:
            return "resting until filled/canceled"
        return f"~{(interval / p) / 60:.0f} min (paper model)"

    def fill(self, niche: str, fill, market_pnl: float | None = None) -> None:
        """Niche channel: an order (typically maker) filled."""
        fields = [
            ("Market", fill.market_id, True),
            ("Side", fill.side.value.upper(), True),
            ("Qty", str(fill.quantity), True),
            ("Price (YES-eq)", f"{fill.price:.2f}", True),
            ("Fee", f"${fill.fee:.2f}", True),
            ("Liquidity", "maker" if fill.is_maker else "taker", True),
            ("Market P&L", f"${market_pnl:+.2f}" if market_pnl is not None
             else "open (unsettled)", True),
        ]
        self.send_to_niche(niche, self._embed(
            "📥 Fill", fields, GOOD, footer_niche=niche), critical=True)

    def settlement(self, niche: str, market_id: str, outcome_yes: bool,
                   pnl: float, prediction_prob: float) -> None:
        """Niche channel: market resolved — outcome, P&L, calibration note."""
        outcome = "YES" if outcome_yes else "NO"
        correct = (prediction_prob >= 0.5) == outcome_yes
        note = (f"model predicted {prediction_prob:.2f}, outcome {outcome} — "
                + ("correct" if correct else "wrong"))
        if pnl > 0.005:
            color = GOOD
        elif pnl < -0.005:
            color = BAD
        else:
            color = WARN
        fields = [
            ("Market", market_id, True),
            ("Outcome", outcome, True),
            ("P&L", f"${pnl:+.2f}", True),
            ("Calibration", note, False),
        ]
        self.send_to_niche(niche, self._embed(
            "🏁 Market settled", fields, color, footer_niche=niche),
            critical=True)

    def ai_adjustment(self, niche: str, prediction, market) -> None:
        """Niche channel: AI actually moved the probability."""
        adj = prediction.ai_adjustment
        if adj is None:
            return
        delta = adj.applied_prob - prediction.quant_prob
        fields = [
            ("Market", market.title, True),
            ("Quant prob", f"{prediction.quant_prob:.3f}", True),
            ("AI adjusted", f"{adj.applied_prob:.3f}", True),
            ("Delta", f"{delta:+.3f}"
             + (" (clamped)" if adj.clamped else ""), True),
            ("Confidence", f"{adj.confidence:.2f}", True),
            ("Sources queried", ", ".join(adj.sources_queried) or "none", True),
            ("Rationale", adj.rationale[:300] or "—", False),
        ]
        self.send_to_niche(niche, self._embed(
            "🤖 AI adjustment", fields, AI, footer_niche=niche), critical=True)

    def ai_human_action_required(self, niche: str, market_id: str,
                                 description: str) -> None:
        """SYSTEM channel: AI found an improvement that needs a human."""
        fields = [
            ("Niche", niche, True),
            ("Market", market_id, True),
            ("What to do", description[:1000] or "—", False),
        ]
        self.send_to_system(self._embed(
            "⚠️ onus4 Suggestion — Human Action Required", fields, WARN,
            footer_niche=niche), critical=True)

    def calibration_update(self, niche: str, report: dict) -> None:
        """Niche channel, after the daily feedback loop — the 'is it
        improving?' signal."""
        trend = {"improving": "📈 improving", "worsening": "📉 worsening",
                 "flat": "➡️ flat"}.get(report.get("brier_trend", ""), "—")

        def num(key, fmt="{:.4f}"):
            v = report.get(key)
            return fmt.format(v) if v is not None else "n/a"

        fields = [
            ("Settled n", str(report.get("n", 0)), True),
            ("Brier (quant)", num("quant_brier"), True),
            ("Brier (final)", num("final_brier"), True),
            ("Log loss (final)", num("final_log_loss"), True),
            ("ROI", num("roi", "{:+.1%}"), True),
            ("Total bets", str(report.get("total_bets", 0)), True),
            ("Win rate", num("win_rate", "{:.1%}"), True),
            ("AI helped/hurt", f"{report.get('ai_helped_count', 0)}/"
                               f"{report.get('ai_hurt_count', 0)}", True),
            ("Trend vs last report", trend, True),
            ("Realized P&L", f"${report.get('realized_pnl', 0):+.2f}", True),
        ]
        self.send_to_niche(niche, self._embed(
            f"📊 {niche} calibration update", fields, AI, footer_niche=niche),
            critical=True)

    # ------------------------------------------------------ discovery events
    def discovery_complete(self, niche: str, markets: list) -> None:
        """Niche channel. Posts after each discovery pass. Compact — one embed,
        fires every ~30 min so it stays tight."""
        n = len(markets)
        top = sorted(markets, key=lambda m: getattr(m, "volume", 0),
                     reverse=True)[:3]
        top_lines = "\n".join(
            f"• {m.title[:70]} (vol {getattr(m, 'volume', 0):,})"
            for m in top) or "—"
        cats = sorted({m.category for m in markets if getattr(m, "category", "")})
        interval = (cfg_get(self.config, "scan_interval_seconds", 300)
                    * cfg_get(self.config, "discovery_interval_scans", 6))
        next_scan = _rel_time(time.time() + interval)
        fields = [
            ("Markets discovered", str(n), True),
            ("Categories", ", ".join(cats)[:200] or "—", True),
            ("Next discovery", next_scan, True),
            ("Top by volume", top_lines, False),
        ]
        self.send_to_niche(niche, self._embed(
            f"🔍 {niche}: {n} markets discovered", fields, INFO,
            footer_niche=niche))

    def new_market_found(self, niche: str, market) -> None:
        """Niche channel. Posts only for genuinely NEW markets (first seen)."""
        bid, ask = getattr(market, "yes_bid", None), getattr(market, "yes_ask", None)
        price = (f"{bid:.2f} bid / {ask:.2f} ask"
                 if bid is not None and ask is not None else "no quotes")
        implied = f"{market.mid:.3f}" if getattr(market, "mid", None) is not None \
            else "—"
        meta = getattr(market, "metadata", {}) or {}
        meta_str = ", ".join(f"{k}={v}" for k, v in meta.items()
                             if v and k != "matched_by")[:200] or "—"
        fields = [
            ("Market", market.title, False),
            ("Ticker", market.market_id, True),
            ("Series", getattr(market, "series_ticker", "") or "—", True),
            ("Volume", f"{getattr(market, 'volume', 0):,}", True),
            ("Price", price, True),
            ("Implied prob", implied, True),
            ("Closes", market.closes_at or "—", True),
            ("Extracted", meta_str, False),
        ]
        self.send_to_niche(niche, self._embed(
            f"🆕 {niche}: new market", fields, EDGE, footer_niche=niche))

    def learning_stored(self, niche: str, learning: dict) -> None:
        """Niche channel. Posts when a new structured learning is extracted."""
        value = learning.get("value", {}) or {}
        summary = ", ".join(f"{k}={v}" for k, v in value.items())[:300]
        fields = [
            ("Type", learning.get("learning_type", "—"), True),
            ("Subject", learning.get("subject", "—"), True),
            ("Key", learning.get("key", "—"), True),
            ("Samples", str(learning.get("sample_size", 0)), True),
            ("Confidence", f"{learning.get('confidence', 0):.2f}", True),
            ("Value", summary or "—", False),
        ]
        self.send_to_niche(niche, self._embed(
            f"📚 {niche}: new learning — {learning.get('subject', '')}",
            fields, AI, footer_niche=niche))

    def guardian_event(self, event_type: str, detail: dict) -> None:
        """SYSTEM channel, synchronous — bypasses queue and rate limiter.
        Breaker trips, kill switch, loss caps, stale-data halts."""
        fields = [("Event", event_type, True)]
        for k, v in list(detail.items())[:10]:
            fields.append((str(k), str(v)[:200], True))
        self.send_to_system(self._embed(
            f"🚨 Guardian — {event_type}", fields, BAD), immediate=True)
