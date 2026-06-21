"""System-control surface: the dashboard→orchestrator command queue, the niche
on/off toggles, the key→JSON system-state snapshots, the orchestrator's live
phase heartbeat, and the WARNING+ error ring buffer. One bounded context — the
mutable-from-outside control plane and liveness instrumentation."""

from __future__ import annotations

import json
from typing import Optional

from store.db import now_iso


class SystemRepo:
    def __init__(self, db) -> None:
        self._db = db

    # ------------------------------------------------- dashboard commands
    def get_pending_dashboard_commands(self, limit: int = 50) -> list[dict]:
        """Pending commands oldest-first — the orchestrator's work list."""
        rows = self._db.query(
            "SELECT * FROM dashboard_commands WHERE status='pending' "
            "ORDER BY issued_at, id LIMIT ?", (int(max(1, limit)),))
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["params"] = json.loads(d.get("params_json") or "{}")
            except (json.JSONDecodeError, ValueError):
                d["params"] = {}
            out.append(d)
        return out

    def mark_dashboard_command(self, command_id: int, status: str,
                               result_message: str = "") -> None:
        """Mark a command 'applied' | 'failed' | 'rejected' with a message and
        the time it was processed."""
        self._db.execute(
            "UPDATE dashboard_commands SET status=?, applied_at=?, "
            "result_message=? WHERE id=?",
            (status, now_iso(), str(result_message)[:500], int(command_id)))

    # ----------------------------------------------------------- niche toggle
    def get_niche_status(self, niche: str) -> Optional[dict]:
        """One niche's toggle row, or None if never recorded (the caller treats
        an absent row as enabled — opt-out, not opt-in)."""
        rows = self._db.query(
            "SELECT * FROM niche_status WHERE niche=? LIMIT 1", (niche,))
        if not rows:
            return None
        d = dict(rows[0])
        d["enabled"] = bool(d.get("enabled"))
        return d

    def list_niche_statuses(self) -> list[dict]:
        """Every recorded niche toggle row, ordered by niche name."""
        rows = self._db.query("SELECT * FROM niche_status ORDER BY niche")
        out = []
        for r in rows:
            d = dict(r)
            d["enabled"] = bool(d.get("enabled"))
            out.append(d)
        return out

    def set_niche_enabled(self, niche: str, enabled: bool,
                          reason: str = "", notes: str = "") -> None:
        """Enable/disable a niche, stamping the appropriate transition time and
        the operator's reason/notes. Upserts so a freshly added niche is created
        on first toggle."""
        now = now_iso()
        ts_col = "last_enabled_at" if enabled else "last_disabled_at"
        self._db.execute(
            f"INSERT INTO niche_status "
            f"(niche, enabled, disabled_reason, operator_notes, "
            f" last_updated_at, {ts_col}) VALUES (?,?,?,?,?,?) "
            f"ON CONFLICT(niche) DO UPDATE SET enabled=excluded.enabled, "
            f"disabled_reason=excluded.disabled_reason, "
            f"operator_notes=excluded.operator_notes, "
            f"last_updated_at=excluded.last_updated_at, "
            f"{ts_col}=excluded.{ts_col}",
            (niche, 1 if enabled else 0, "" if enabled else reason,
             notes, now, now))

    # --------------------------------------------------------- system state
    def set_system_state(self, key: str, value: dict) -> None:
        """Upsert a key→JSON system-state snapshot (e.g. the dashboard pulse)."""
        self._db.execute(
            "INSERT INTO system_state (key, value_json, updated_at) "
            "VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET "
            "value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, default=str), now_iso()))

    def get_system_state(self, key: str) -> Optional[dict]:
        rows = self._db.query(
            "SELECT value_json FROM system_state WHERE key=? LIMIT 1", (key,))
        if not rows:
            return None
        try:
            return json.loads(rows[0]["value_json"] or "{}")
        except (json.JSONDecodeError, ValueError):
            return None

    def delete_system_state(self, key: str) -> int:
        """Remove one system-state key. Returns rows deleted (0 or 1). Used by the
        niche wipe to clear niche-owned snapshots (board, dedup, theses) that have
        no niche column of their own."""
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM system_state WHERE key=?", (key,))
            return max(0, cur.rowcount or 0)

    # ---------------------------------------------------- orchestrator phase
    def update_orchestrator_phase(self, phase: str,
                                  detail: Optional[dict] = None) -> None:
        """Publish the orchestrator's current phase. ``phase_started_at`` is
        bumped only when the phase label changes; ``last_updated_at`` and the
        detail blob refresh every call (cheap heartbeat on a single row)."""
        now = now_iso()
        payload = json.dumps(detail or {}, default=str)
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT phase FROM orchestrator_state WHERE state_id=1"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO orchestrator_state (state_id, phase, "
                    "phase_started_at, phase_detail_json, last_updated_at) "
                    "VALUES (1,?,?,?,?)", (phase, now, payload, now))
            elif row["phase"] == phase:
                conn.execute(
                    "UPDATE orchestrator_state SET phase_detail_json=?, "
                    "last_updated_at=? WHERE state_id=1", (payload, now))
            else:
                conn.execute(
                    "UPDATE orchestrator_state SET phase=?, phase_started_at=?, "
                    "phase_detail_json=?, last_updated_at=? WHERE state_id=1",
                    (phase, now, payload, now))

    def get_orchestrator_state(self) -> Optional[dict]:
        rows = self._db.query(
            "SELECT * FROM orchestrator_state WHERE state_id=1 LIMIT 1")
        if not rows:
            return None
        d = dict(rows[0])
        try:
            d["phase_detail"] = json.loads(d.get("phase_detail_json") or "{}")
        except (json.JSONDecodeError, ValueError):
            d["phase_detail"] = {}
        return d

    # ------------------------------------------------------- error ring buffer
    def record_recent_error(self, severity: str, module: str, message: str,
                            context: Optional[dict] = None,
                            max_rows: int = 1000) -> None:
        """Append a WARNING+ record and rotate the ring buffer to ``max_rows``.
        Called by the store/error_logging handler; best-effort by construction."""
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO recent_errors (occurred_at, severity, module, "
                "message, context_json) VALUES (?,?,?,?,?)",
                (now_iso(), str(severity)[:20], str(module or "")[:120],
                 str(message or "")[:1000],
                 json.dumps(context or {}, default=str)))
            conn.execute(
                "DELETE FROM recent_errors WHERE error_id NOT IN "
                "(SELECT error_id FROM recent_errors "
                " ORDER BY error_id DESC LIMIT ?)", (int(max(1, max_rows)),))

    def get_recent_errors(self, limit: int = 200) -> list[dict]:
        """Recent WARNING+ records, newest first."""
        rows = self._db.query(
            "SELECT * FROM recent_errors ORDER BY error_id DESC LIMIT ?",
            (int(max(1, limit)),))
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["context"] = json.loads(d.get("context_json") or "{}")
            except (json.JSONDecodeError, ValueError):
                d["context"] = {}
            out.append(d)
        return out
