"""Compact system heartbeat for the system Discord channel."""

from __future__ import annotations

from reporting.embeds.style import INFO, WARN, make_embed


def _scan_age(last_scans: dict) -> str:
    if not last_scans:
        return "no scans yet"
    parts = []
    for name in sorted(last_scans):
        t = last_scans[name]
        if t:
            import time
            mins = max(0, int((time.time() - float(t)) / 60))
            parts.append(f"{name} {mins}m")
        else:
            parts.append(f"{name} never")
    return " · ".join(parts)[:256]


def pulse_card(payload: dict) -> dict:
    guardian = payload.get("guardian", {}) or {}
    tripped = guardian.get("circuit_breaker_latched")
    mode = str(payload.get("mode", "?"))
    cash = float(payload.get("cash", 0) or 0)
    day_pnl = float(guardian.get("day_pnl", 0) or 0)
    niches = payload.get("niches", []) or []
    niche_ok = " · ".join(f"{n} ok" for n in sorted(niches)) or "none"
    title = "💚 onus4 alive" if not tripped else "⚠️ onus4 — circuit breaker"
    title += f" · {mode}"

    fields = [
        ("Status", f"Cash ${cash:.0f} · Day P&L ${day_pnl:+.2f}", False),
        ("Niches", niche_ok, False),
        ("Last scan", _scan_age(payload.get("last_scans", {})), False),
    ]
    color = WARN if tripped else INFO
    return make_embed(title, fields, color, footer_niche="system")
