"""The once-daily attribution run — one sport's settled sample, graded, stored.

Single responsibility: at most once per Central day per sport, read the sport's
settled receipts joined to their evidence (``settled_with_evidence``), run the
pure attribution math over them (``props_core.attribution``), and persist the
report to system_state under ``{sport}_attribution`` — where the feed reader
serializes it for the site and the (config-gated) feedback dial reads its
dampeners. The niche supplies only its sport key and model epoch; everything
else is shared, which is what makes a future sport inherit the whole loop for
free. Best-effort: a failed pass logs and retries on the next scan.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# The system_state key one sport's report lives under.
STATE_KEY = "{sport}_attribution"

# How many settled rows the daily read grades (newest first) — enough for
# stable per-factor cells without rereading a whole season every day.
_SAMPLE_LIMIT = 800


def run_attribution_cycle(memory, *, sport: str, epoch=None,
                          limit: int = _SAMPLE_LIMIT) -> dict | None:
    """Compute + persist ``{sport}_attribution`` for today; None when today's
    report already exists (the once-daily guard), when the stores aren't
    wired, or on any failure. The stored shape:

        {as_of, date_ct, epoch, settled, factors, misses, dampeners}
    """
    repo = getattr(memory, "output_feed", None) if memory else None
    system = getattr(memory, "system", None) if memory else None
    if repo is None or system is None:
        return None
    key = STATE_KEY.format(sport=str(sport))
    try:
        from core.timefmt import now_utc, to_central
        now = now_utc()
        today = to_central(now).date().isoformat()
        prior = system.get_system_state(key) or {}
        if prior.get("date_ct") == today:
            return None                        # today's report already stands
        from props_core.attribution import attribution_report
        rows = repo.settled_with_evidence(sport, epoch=epoch, limit=limit)
        report = attribution_report(rows)
        state = {"as_of": now.isoformat(), "date_ct": today,
                 "epoch": epoch, **report}
        system.set_system_state(key, state)
        log.info("%s: attribution over %d settled row(s), %d factor(s), "
                 "%d dampener(s)", key, report["settled"],
                 len(report["factors"]), len(report["dampeners"]))
        return state
    except Exception:  # noqa: BLE001 — learning decoration, never the scan
        log.exception("%s: attribution cycle failed", key)
        return None
