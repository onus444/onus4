"""Shared embed styling for phone-readable Discord cards."""

from __future__ import annotations

from core.timefmt import (fmt_clock_central, fmt_footer, fmt_relative,
                          from_epoch, now_utc)

# Embed colors (decimal RGB) — match discord_reporter.py.
GOOD = 0x2ECC71
WARN = 0xF39C12
BAD = 0xE74C3C
INFO = 0x3498DB
EDGE = 0x9B59B6
AI = 0x1ABC9C


def _footer_ts(t=None) -> str:
    return fmt_footer(from_epoch(t) if t else now_utc())


def make_embed(title: str, fields: list[tuple[str, str, bool]], color: int,
               *, footer_niche: str = "system", description: str = "",
               url: str = "") -> dict:
    embed = {
        "title": str(title)[:256],
        "color": color,
        "fields": [
            {"name": str(name)[:256], "value": str(value)[:1024] or "—",
             "inline": bool(inline)}
            for name, value, inline in fields
        ][:25],
        "footer": {"text": f"onus4 • {footer_niche} • {_footer_ts()}"},
    }
    if description:
        embed["description"] = str(description)[:4000]
    if url:
        # A title url makes the card headline a clickable link (e.g. straight to
        # the Kalshi market). Discord ignores an empty/invalid url.
        embed["url"] = str(url)
    return embed


def rel_time(epoch) -> str:
    if not epoch:
        return "unknown"
    return fmt_relative(from_epoch(epoch))


def clock_time(epoch) -> str:
    """Central wall-clock time for a today-only card: '7:05 PM CDT'."""
    if not epoch:
        return "time TBD"
    return fmt_clock_central(from_epoch(epoch))


def pct(prob: float) -> str:
    return f"{prob * 100:.0f}%"


def prob_line(quant, final, adj=None) -> str:
    if final is None:
        return "—"
    if adj is not None and quant is not None and abs(final - quant) > 1e-9:
        return f"quant {quant:.2f} → AI {final:.2f}"
    if quant is not None:
        return f"{final:.2f} (quant {quant:.2f})"
    return f"{final:.2f}"
