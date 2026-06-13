"""Guardian: the safety layer. Nothing reaches a venue without passing it.

Gates, in evaluation order (first failure wins, all failures logged):
  1. Kill switch        — file exists → halt everything, including paper.
  2. Live gate          — real-money venues need config flag + env var.
  3. Stale data halt    — prediction built on data older than the limit.
  4. AI veto            — the orchestrator's bounded veto authority.
  5. Loss caps          — daily/weekly realized P&L breach → full halt;
                          circuit breaker at a configurable fraction (the 80%
                          pattern) halts NEW bets early.
  6. Exposure limits    — per-market, per-niche, and total $ at risk.

Guardian decisions are facts about the system, so every denial and every
state transition is written to the ledger's guardian_events table.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field

from config import cfg_get
from edge.edge_engine import BetIntent
from engine.prediction import Prediction
from store.ledger import Ledger

log = logging.getLogger(__name__)


@dataclass
class GuardianDecision:
    approved: bool
    reasons: list[str] = field(default_factory=list)

    @property
    def reason(self) -> str:
        return "; ".join(self.reasons)


class Guardian:
    def __init__(self, config, ledger: Ledger, reporter=None) -> None:
        self.config = config
        self.ledger = ledger
        self.reporter = reporter        # optional DiscordReporter (system channel)
        self._tripped = False           # circuit breaker latch (manual reset)
        self._tripped_reason = ""
        self._last_notified: dict[str, float] = {}

    def notify(self, event_type: str, detail: dict,
               dedup_seconds: float = 600.0) -> None:
        """Push a guardian event to the system Discord channel (synchronous,
        bypasses the reporter queue). Deduplicated per event type so a
        latched condition doesn't spam every scan."""
        if self.reporter is None:
            return
        now = time.time()
        if now - self._last_notified.get(event_type, 0.0) < dedup_seconds:
            return
        self._last_notified[event_type] = now
        try:
            self.reporter.guardian_event(event_type, detail)
        except Exception:  # noqa: BLE001 — reporting must never break trading
            log.exception("guardian: reporter notification failed")

    # ------------------------------------------------------------ checks
    def kill_switch_active(self) -> bool:
        path = cfg_get(self.config, "kill_switch_file", ".kill_switch")
        return bool(path) and os.path.exists(path)

    def live_allowed(self) -> bool:
        cfg_ok = cfg_get(self.config, "live_trading_enabled", False)
        env_ok = getattr(self.config, "live_trading_env", False)
        return bool(cfg_ok and env_ok)

    def _day_start(self) -> float:
        now = time.localtime()
        return time.mktime((now.tm_year, now.tm_mon, now.tm_mday,
                            0, 0, 0, 0, 0, -1))

    def loss_status(self) -> dict:
        day_pnl = self.ledger.realized_pnl(since=self._day_start())
        week_pnl = self.ledger.realized_pnl(since=time.time() - 7 * 86400)
        max_daily = cfg_get(self.config, "max_daily_loss", 50.0)
        max_weekly = cfg_get(self.config, "max_weekly_loss", 150.0)
        breaker = cfg_get(self.config, "circuit_breaker_fraction", 0.8)
        return {
            "day_pnl": day_pnl,
            "week_pnl": week_pnl,
            "daily_cap_hit": day_pnl <= -max_daily,
            "weekly_cap_hit": week_pnl <= -max_weekly,
            "circuit_breaker": (day_pnl <= -max_daily * breaker
                                or week_pnl <= -max_weekly * breaker),
        }

    # ------------------------------------------------------------ verdict
    def approve(self, intent: BetIntent, prediction: Prediction,
                venue_is_live: bool) -> GuardianDecision:
        reasons: list[str] = []

        if self.kill_switch_active():
            reasons.append("kill_switch_active")

        if self._tripped:
            reasons.append(f"circuit_breaker_latched:{self._tripped_reason}")

        if venue_is_live and not self.live_allowed():
            reasons.append("live_trading_gate_closed")

        max_age = cfg_get(self.config, "max_data_age_seconds", 6 * 3600)
        age = time.time() - prediction.data_as_of
        if age > max_age:
            reasons.append(f"stale_data:{age:.0f}s>{max_age}s")

        adj = prediction.ai_adjustment
        if adj is not None and adj.vetoed:
            reasons.append(f"ai_veto:{adj.rationale[:200]}")

        losses = self.loss_status()
        if losses["daily_cap_hit"]:
            self._trip(f"daily_loss_cap day_pnl={losses['day_pnl']}")
            reasons.append("daily_loss_cap_hit")
        elif losses["weekly_cap_hit"]:
            self._trip(f"weekly_loss_cap week_pnl={losses['week_pnl']}")
            reasons.append("weekly_loss_cap_hit")
        elif losses["circuit_breaker"]:
            reasons.append("circuit_breaker_threshold")

        if not reasons:
            reasons.extend(self._check_exposure(intent))

        decision = GuardianDecision(approved=not reasons, reasons=reasons)
        if not decision.approved:
            log.warning("guardian: DENY %s on %s: %s",
                        intent.intent_id[:8], intent.market_id, decision.reason)
            self.ledger.record_guardian_event("deny", {
                "intent_id": intent.intent_id,
                "market_id": intent.market_id,
                "reasons": reasons,
            })
            # System-level halts (not per-bet exposure caps) go to Discord.
            for reason in reasons:
                if reason.startswith(("kill_switch", "stale_data",
                                      "daily_loss_cap", "weekly_loss_cap",
                                      "circuit_breaker")):
                    self.notify(reason.split(":")[0], {
                        "market_id": intent.market_id,
                        "detail": reason,
                    })
        return decision

    def _check_exposure(self, intent: BetIntent) -> list[str]:
        reasons = []
        per_market = cfg_get(self.config, "max_exposure_per_market", 25.0)
        per_niche = cfg_get(self.config, "max_exposure_per_niche", 100.0)
        total_cap = cfg_get(self.config, "max_total_exposure", 250.0)

        if self.ledger.open_exposure(market_id=intent.market_id) + intent.stake_usd > per_market:
            reasons.append("market_exposure_cap")
        if self.ledger.open_exposure(niche=intent.niche) + intent.stake_usd > per_niche:
            reasons.append("niche_exposure_cap")
        if self.ledger.open_exposure() + intent.stake_usd > total_cap:
            reasons.append("total_exposure_cap")
        return reasons

    def remaining_market_capacity(self, market_id: str) -> float:
        per_market = cfg_get(self.config, "max_exposure_per_market", 25.0)
        return max(0.0, per_market - self.ledger.open_exposure(market_id=market_id))

    # ------------------------------------------------------------ breaker
    def _trip(self, reason: str) -> None:
        if not self._tripped:
            self._tripped = True
            self._tripped_reason = reason
            log.critical("guardian: CIRCUIT BREAKER TRIPPED — %s", reason)
            self.ledger.record_guardian_event("circuit_breaker_trip",
                                              {"reason": reason})
            self.notify("circuit_breaker_trip", {"reason": reason},
                        dedup_seconds=0.0)

    def reset_breaker(self) -> None:
        """Manual, deliberate reset (CLI). Logged."""
        self._tripped = False
        self._tripped_reason = ""
        self.ledger.record_guardian_event("circuit_breaker_reset", {})
        log.warning("guardian: circuit breaker manually reset")

    def status(self) -> dict:
        losses = self.loss_status()
        return {
            "kill_switch": self.kill_switch_active(),
            "live_allowed": self.live_allowed(),
            "live_config_flag": cfg_get(self.config, "live_trading_enabled", False),
            "live_env_var": getattr(self.config, "live_trading_env", False),
            "circuit_breaker_latched": self._tripped,
            "tripped_reason": self._tripped_reason,
            **losses,
            "open_exposure_total": self.ledger.open_exposure(),
        }
