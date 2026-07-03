"""Per-scan angle throughput — the observability signal for an angle-mode niche.

Single responsibility: turn the per-game thesis cache and the durable angle
stores into a compact, JSON-able metrics snapshot so an empty or degraded cycle
is VISIBLE (the dashboard shows it; the feed can surface it) instead of silent.
An angle-only niche produces angles, not predictions — so 'zero predictions this
cycle' is meaningless for it; 'N angles built across M in-window games' is the
honest health number.

Pure: consumes already-fetched inputs (the theses store, the thesis repo's
rejection counts + recent angles, the published-feed count) and produces a dict.
No I/O, no niche coupling beyond the shapes it's handed.
"""

from __future__ import annotations

import json

from niches.mlb.thesis_build import EMPTY, READY


def compute_angle_metrics(theses_store: dict, *, games_in_window: int,
                          published_today: int, rejection_counts: dict,
                          recent_angles: list, updated_at: float) -> dict:
    """The per-scan angle throughput snapshot.

    ``theses_store`` is the per-game cache (pk -> definitive-build envelope);
    ``rejection_counts`` is ``{total, by_reason}`` from the gate; ``recent_angles``
    are the thesis repo's recent rows (for the thin-enrichment rate). Every field
    degrades to 0 / empty rather than raising."""
    ready = empty = angles_cached = final_games = 0
    for env in (theses_store or {}).values():
        if not isinstance(env, dict):
            continue
        status = env.get("status")
        if status == READY:
            ready += 1
        elif status == EMPTY:
            empty += 1
        angles_cached += len(env.get("cards") or [])
        if env.get("final"):
            final_games += 1
    thin = _thin_count(recent_angles or [])
    rc = rejection_counts or {}
    return {
        "updated_at": updated_at,
        "games_in_window": int(games_in_window),
        "games_with_angles": ready,
        "games_no_angles": empty,
        "games_finalized": final_games,
        "angles_cached": angles_cached,
        "angles_published_today": int(published_today),
        "angles_suppressed_total": int(rc.get("total") or 0),
        "angles_suppressed_by_reason": dict(rc.get("by_reason") or {}),
        "thin_recent": thin,
        "thin_recent_sample": len(recent_angles or []),
        # The single at-a-glance health bit: in-window games but nothing built is
        # the 'empty cycle' the old 'zero predictions' false alarm was groping at.
        "empty_cycle": bool(games_in_window > 0
                            and ready == 0 and angles_cached == 0),
    }


def _thin_count(recent_angles: list) -> int:
    """How many recent angles carried a ``thin_enrichment`` validation flag."""
    n = 0
    for row in recent_angles:
        raw = row.get("evidence_json")
        if not raw:
            continue
        try:
            flags = (json.loads(raw) or {}).get("validation_flags") or []
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if any(str(f).startswith("thin_enrichment") for f in flags):
            n += 1
    return n
