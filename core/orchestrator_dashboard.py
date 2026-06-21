"""Dashboard / liveness bridge for the orchestrator (mixin).

Single responsibility: everything the orchestrator publishes for, or reads from,
the read-only dashboard — the current work phase + heartbeat, the per-10s pending
dashboard-command poll, the runtime snapshot + process-liveness pulse, the Discord
system pulse payload, and the daily following-status digest.

A mixin, not a free-standing object: identical ``self`` (memory, reporter,
niches, venue, ledger, guardian, llm_budget, audit_budget, config, the pause /
disabled / phase / last-scan in-process state) and byte-identical behavior. This
is the orchestrator's "talk to the operator surface" seam, kept out of the scan
core.
"""

from __future__ import annotations

import logging
import os
import time

from config import cfg_get

log = logging.getLogger(__name__)


class DashboardBridgeMixin:
    def _emit_following_status(self) -> None:
        """Daily: what the bot is actively following + any pending data
        requests. Posted to the system channel."""
        followed = {name: self.memory.get_followed_markets(name)
                    for name in self.niches}
        pending = self.memory.get_pending_data_requests()
        try:
            self.reporter.following_status(followed, pending)
        except Exception:  # noqa: BLE001 — reporting must not break the loop
            log.exception("following_status emit failed")

    # -------------------------------------------------- live activity (S12)
    def _set_phase(self, phase: str, detail: dict = None) -> None:
        """Publish the orchestrator's current phase for the activity dashboard.
        A cheap update on a single-row table. Niche-agnostic: the phase label and
        any per-niche context arrive from the caller (this helper holds no niche
        knowledge). Best-effort — a publish failure never affects trading."""
        self._phase = phase
        self._phase_detail = detail or {}
        try:
            self.memory.update_orchestrator_phase(phase, self._phase_detail)
        except Exception:  # noqa: BLE001 — instrumentation is never load-bearing
            log.exception("orchestrator: phase publish failed (%s)", phase)

    def _heartbeat(self) -> None:
        """Re-publish the current phase to refresh its ``last_updated_at`` without
        changing the label or its 'in this phase since' stamp. Driven by the 10s
        dashboard-command poll so the liveness signal stays fresh during the idle
        gap between scans (when the single scheduler thread is free). A long scan
        keeps the phase fresh on its own via the per-market ``_set_phase`` calls.
        Best-effort, exactly like ``_set_phase``."""
        self._set_phase(self._phase, self._phase_detail)

    # -------------------------------------------------- dashboard commands (S8)
    def _poll_dashboard_commands(self) -> None:
        """Apply pending dashboard commands. Runs every 10s (wiring only).

        Each command is fetched, dispatched to its handler, and marked
        applied/rejected/failed — a single command's failure can never crash the
        loop or affect the others. Afterward a small liveness snapshot is written
        for the dashboard's home hero (last pulse, bankroll, mode, guardian,
        budget, paused state)."""
        from core.dashboard_commands import (DashboardCommandError,
                                             apply_dashboard_command)
        try:
            pending = self.memory.get_pending_dashboard_commands()
        except Exception:  # noqa: BLE001 — a DB hiccup must not kill the loop
            log.exception("dashboard: failed to read pending commands")
            pending = []
        for cmd in pending:
            cmd_id = cmd.get("id")
            ctype = cmd.get("command_type", "")
            try:
                msg = apply_dashboard_command(self, ctype, cmd.get("params", {}))
                self.memory.mark_dashboard_command(cmd_id, "applied", msg)
                log.info("dashboard command %s applied: %s", ctype, msg)
            except DashboardCommandError as exc:
                log.warning("dashboard command %s rejected: %s", ctype, exc)
                self.memory.mark_dashboard_command(cmd_id, "rejected", str(exc))
            except Exception as exc:  # noqa: BLE001 — one bad command ≠ stop
                log.exception("dashboard command %s failed", ctype)
                self.memory.mark_dashboard_command(cmd_id, "failed", str(exc))
        self._write_dashboard_snapshot()
        # Liveness heartbeat: refresh the current phase's last_updated_at so the
        # /activity "Now" widget doesn't flip to "stale" during the idle gap
        # between scans (the gap can exceed the 180s staleness threshold). Cheap
        # single-row touch; runs on the same free-thread 10s cadence as the
        # snapshot above. During a scan the thread is busy and the per-market
        # _set_phase calls cover liveness instead.
        self._heartbeat()

    def _write_dashboard_snapshot(self) -> None:
        """Persist the orchestrator's live runtime state the dashboard can't
        recompute from the databases alone (paper cash, mode/venue, guardian
        status, LLM budget, pause/disabled state) plus a heartbeat timestamp.
        Best-effort: a snapshot failure must never affect trading."""
        try:
            payload = self._pulse_payload()
            payload["paused"] = self._paused
            payload["disabled_niches"] = sorted(self._disabled_niches)
            payload["llm_budget"] = self.llm_budget.status()
            # Surface the audit schedule (now once-nightly, not an interval) +
            # the auditor's own budget so /improvements shows when it next runs.
            payload["audit_schedule"] = "nightly"
            payload["audit_daily_run_hour_ct"] = cfg_get(
                self.config, "audit_daily_run_hour_ct", 23)
            payload["last_audit_date"] = getattr(self, "_last_audit_date", None)
            payload["audit_budget"] = self.audit_budget.status()
            payload["pulse_at"] = time.time()
            self.memory.set_system_state("dashboard_pulse", payload)
        except Exception:  # noqa: BLE001 — liveness snapshot is best-effort
            log.exception("dashboard: snapshot write failed")

    def _write_liveness_pulse(self) -> None:
        """Process-liveness signal for the dashboard hero. Written by a dedicated
        daemon thread (``LivenessHeartbeat``) on a fixed cadence, independent of
        the single scheduler thread — so a long startup ritual or scan can't
        freeze the 'bot is alive' dot. Deliberately tiny: ONLY a timestamp + pid,
        never phase or runtime state (those stay on the work thread so a real
        hang is still visible as a stale phase). Best-effort."""
        try:
            self.memory.set_system_state(
                "liveness_pulse", {"pulse_at": time.time(), "pid": os.getpid()})
        except Exception:  # noqa: BLE001 — liveness is never load-bearing
            log.exception("dashboard: liveness pulse write failed")

    def _pulse_payload(self) -> dict:
        balance = self.venue.get_balance()
        return {
            "venue": self.venue.name,
            "mode": "LIVE" if self.venue.is_live() else "PAPER",
            "cash": balance.cash,
            "exposure": self.ledger.open_exposure(),
            "guardian": self.guardian.status(),
            "niches": list(self.niches),
            "last_scans": dict(self._last_scan_at),
        }

    def _pulse(self) -> None:
        self.reporter.pulse(self._pulse_payload())
