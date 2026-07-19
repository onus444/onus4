"""The once-daily data-audit run — one sport's layer report, computed, stored.

Single responsibility: at most once per Central day per sport, read the
sport's settled receipts joined to their evidence (the same
``settled_with_evidence`` read the attribution cycle grades from), run the
pure data-audit math over the layer stamps, and persist the report under
``{sport}_data_audit`` — where the weekly autopsy, the readiness probe, and
the (config-gated) data-confidence dial read it. The niche supplies only its
sport key and epoch; a future sport inherits the audit by stamping its data
ledger. Best-effort: a failed pass logs and retries next scan.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

STATE_KEY = "{sport}_data_audit"
_SAMPLE_LIMIT = 800


def run_data_audit_cycle(memory, *, sport: str, epoch=None,
                         limit: int = _SAMPLE_LIMIT) -> dict | None:
    """Compute + persist ``{sport}_data_audit`` for today; None when today's
    report already stands, the stores aren't wired, or on any failure. Stored
    shape: ``{as_of, date_ct, epoch, settled, layers: [...]}``."""
    repo = getattr(memory, "output_feed", None) if memory else None
    system = getattr(memory, "system", None) if memory else None
    if repo is None or system is None:
        return None
    key = STATE_KEY.format(sport=str(sport))
    try:
        from core.timefmt import now_utc, to_central
        now = now_utc()
        today = to_central(now).date().isoformat()
        if (system.get_system_state(key) or {}).get("date_ct") == today:
            return None
        from props_core.data_audit import data_audit_report
        rows = repo.settled_with_evidence(sport, epoch=epoch, limit=limit)
        report = data_audit_report(rows)
        state = {"as_of": now.isoformat(), "date_ct": today,
                 "epoch": epoch, **report}
        system.set_system_state(key, state)
        log.info("%s: data audit over %d settled row(s), %d layer(s)",
                 key, report["settled"], len(report["layers"]))
        return state
    except Exception:  # noqa: BLE001 — learning decoration, never the scan
        log.exception("%s: data audit cycle failed", key)
        return None
