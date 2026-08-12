"""Say whether a slate was actually READ — one sport-agnostic rule.

Single responsibility: turn a slate fetch's outcome into the stamp the board and
feed carry, so "we looked and there are no games" and "we could not look" can
never render identically. Every niche feeds its fetch outcome through this rule —
there is no per-sport fork (the same shape as ``core.slate_window``, which owns
WHICH games belong; this owns WHETHER the list can be trusted at all).

Why it exists: a refused feed and a genuine off-day are both "zero games" to a
caller. Only this distinction stops an empty list from being published as a
confident, false "no games today" — the failure mode that hid an ESPN 403 behind
a calm empty board for every ESPN-backed sport.

The absent case reads as OK on purpose: the fields are additive, so a document
written before they existed means "we looked", never "unknown".

Pure: no I/O, no sport knowledge, no state.
"""

from __future__ import annotations

# The slate was read. An empty game list here is a real, trustworthy off-day.
OK = "ok"
# The slate could NOT be read (the upstream refused/broke). An empty game list
# here means nothing — it must never be presented as an off-day.
SOURCE_ERROR = "source_error"


def stamp(slate_error: str | None) -> dict:
    """The board fields describing whether today's slate was read. ``None``
    means the fetch succeeded; any message means it failed."""
    return {"slate_status": SOURCE_ERROR if slate_error else OK,
            "slate_error": slate_error or None}


def status_of(board: dict | None) -> str:
    """One board's/feed's slate status, defaulting to :data:`OK` when the field
    is absent or unrecognized — an older document without the stamp predates it
    and described a real read."""
    value = (board or {}).get("slate_status")
    return SOURCE_ERROR if value == SOURCE_ERROR else OK


def failed(board: dict | None) -> bool:
    """Whether this board's game list is untrustworthy (the fetch failed) — the
    one test a renderer needs before showing an 'empty slate' message."""
    return status_of(board) == SOURCE_ERROR
