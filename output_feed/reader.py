"""Assemble the versioned feed document — the ONE read surface Parlay Bay gets.

Single responsibility: join what the engine already persisted (today's board
snapshot, the durable published angles, the settled per-type track record, the
gate's suppression counts, the bet-type predictability ranking) into the frozen
v1 document. It reads engine stores and exposes the contract; it holds no
modeling logic and computes nothing new.

Free-tier surface: ``games`` (teams, first pitch, starters, state, the
plain-language intel bullets), ``scan`` (cadence indicator), ``track_record``.
Paid surface: ``angles`` (the specific published leans with full reasoning,
confidence + predictability tiers, immutable ``angle_id``). Entitlement is the
consumer's job — the feed is the complete contract.
"""

from __future__ import annotations

import time

from output_feed.schema import (DISCLAIMER, FEED_VERSION, angle_view,
                                result_view)


def build_feed(memory, board: dict | None = None,
               scan_interval_seconds: float | None = None,
               now_fn=time.time) -> dict:
    """The current feed document (contract v1). Every block degrades to empty
    rather than raising — a partially-warm engine still produces a valid feed."""
    board = board if board is not None else _stored_board(memory)
    date_ct = _today_ct()
    return {
        "feed_version": FEED_VERSION,
        "generated_at": now_fn(),
        "date_ct": date_ct,
        "disclaimer": DISCLAIMER,
        "scan": _scan_block(board, scan_interval_seconds),
        "throughput": _throughput(memory),
        "games": [_free_game_view(g, memory)
                  for g in (board or {}).get("games") or []],
        "angles": _published_angles(memory, date_ct),
        "results": _recent_results(memory),
        "track_record": _track_record(memory),
        "bet_type_predictability": _predictability(memory),
    }


# ------------------------------------------------------------------ internals
def _today_ct() -> str:
    from core.timefmt import now_utc, to_central
    return to_central(now_utc()).date().isoformat()


def _stored_board(memory) -> dict:
    try:
        raw = memory.system.get_system_state("mlb_live_board") or {}
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _scan_block(board: dict | None, scan_interval_seconds) -> dict:
    """The live-cadence indicator ('last scanned Xm ago / next in Ym')."""
    return {
        "last_scan_at": (board or {}).get("as_of"),
        "scan_interval_seconds": scan_interval_seconds,
    }


def _throughput(memory) -> dict:
    """The per-scan angle-throughput summary (games in window, angles built
    today, gate suppressions, the empty-cycle flag) — the free-tier 'how much
    have we analyzed today' signal and the operator's health check. Empty when
    the niche hasn't published metrics yet."""
    try:
        raw = memory.system.get_system_state("mlb_angle_metrics") or {}
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _free_game_view(game: dict, memory=None) -> dict:
    """One game's free-tier entry: who plays, when, the starters, the
    plain-language 'what we've gathered' bullets — and how many published
    angles it supports (the tease), never the angles themselves.

    ``purchasable`` is the one boolean the consumer renders its unlock button
    off: this game has ready angles to sell right now. ``results_available``
    says the game has settled receipts to show (the post-game trust view)."""
    theses = game.get("theses") or []
    purchasable = bool(game.get("theses_status") == "ready" and theses)
    return {
        "game_pk": game.get("game_pk"),
        "home_team": game.get("home_team"),
        "away_team": game.get("away_team"),
        "first_pitch": game.get("game_datetime"),
        "state": game.get("state"),
        "home_pitcher": game.get("home_pitcher"),
        "away_pitcher": game.get("away_pitcher"),
        "intel": game.get("intel") or [],
        "n_angles": len(theses),
        "angles_status": game.get("theses_status"),
        "angles_reason": game.get("theses_reason"),
        "purchasable": purchasable,
        "results_available": _has_results(memory, game.get("game_pk")),
    }


def _has_results(memory, game_pk) -> bool:
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or game_pk is None:
        return False
    try:
        return bool(repo.results_for_game(game_pk))
    except Exception:  # noqa: BLE001
        return False


def _recent_results(memory, limit: int = 150) -> list[dict]:
    """The rolling receipts block: the most recently settled published angles,
    graded for accuracy (projected vs actual + the plain-language note). Free
    tier by design — the receipts ARE the trust mechanism."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None:
        return []
    try:
        return [result_view(r) for r in repo.recent_results(limit=limit)]
    except Exception:  # noqa: BLE001 — an empty block beats a broken feed
        return []


def _published_angles(memory, date_ct: str) -> list[dict]:
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None:
        return []
    try:
        return [angle_view(r) for r in repo.angles_for_date(date_ct)]
    except Exception:  # noqa: BLE001 — an empty block beats a broken feed
        return []


def _track_record(memory) -> dict:
    """The per-bet-type track record since inception (§ trust hook): win-rates,
    realized ROI, calibration, and the gate's honest suppression counts."""
    repo = getattr(memory, "mlb_thesis", None) if memory else None
    if repo is None:
        return {"winrates": [], "roi": [], "calibration": [],
                "projection_accuracy": [], "clv": [], "by_confidence": [],
                "suppressed": {"total": 0, "by_reason": {}}}
    out = {}
    for key, fn in (("winrates", repo.type_winrates),
                    ("roi", repo.type_roi),
                    ("calibration", repo.type_calibration),
                    ("projection_accuracy", repo.type_projection_accuracy),
                    ("clv", repo.type_clv),
                    ("by_confidence", repo.confidence_hit_rates)):
        try:
            out[key] = fn()
        except Exception:  # noqa: BLE001
            out[key] = []
    try:
        out["suppressed"] = repo.rejection_counts()
    except Exception:  # noqa: BLE001
        out["suppressed"] = {"total": 0, "by_reason": {}}
    return out


def _predictability(memory) -> list[dict]:
    """The bet-type predictability ranking (structural priors, empirically
    tilted once types have a settled record) — what the product leads with."""
    try:
        from bet_priority import rank_bet_types, score_bet_types
        repo = getattr(memory, "mlb_thesis", None) if memory else None
        if repo is None:
            return rank_bet_types()
        return rank_bet_types(score_bet_types(
            roi_rows=repo.type_roi(), calibration_rows=repo.type_calibration()))
    except Exception:  # noqa: BLE001
        return []
