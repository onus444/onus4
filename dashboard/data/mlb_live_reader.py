"""Read-only access to the MLB live board the niche publishes each scan.

The dashboard cannot import the niche (the slate + game-state logic lives behind
the import boundary), so the MLB niche writes a fully-assembled board — today's
games with their live/pregame/final state and the props it has identified — into
the ``mlb_live_board`` system_state key once per scan. This reader loads that
snapshot, merges orchestrator scan cadence, and attaches ledger prediction
features for operator-facing enrichment bullets.
"""

from __future__ import annotations

import json
import time

from dashboard.data import activity_reader as act
from dashboard.data import ledger_reader as led
from dashboard.data import memory_reader as mem
from dashboard.data.mlb_board_format import enrichment_bullets_from_features

_BOARD_KEY = "mlb_live_board"


def get_live_board(memory_path: str, ledger_path: str | None = None) -> dict:
    """Latest MLB live board plus scan status and enrichment intel."""
    board = mem.get_system_state(memory_path, key=_BOARD_KEY) or {}
    games = board.get("games") or []
    unmatched = board.get("unmatched_props") or []
    top = board.get("top_candidates") or []
    if ledger_path:
        _attach_prop_intel(games, unmatched, ledger_path)
    scan = _scan_status(memory_path)
    n_action = sum(len(g.get("actionable_props") or []) for g in games)
    # Venue-agnostic theses (the product) ride on each game entry; the settled
    # per-type win-rates ('which angles actually win') are published separately
    # by the niche's settlement pass.
    winrates = mem.get_system_state(memory_path, key="mlb_thesis_winrates") or []
    roi = mem.get_system_state(memory_path, key="mlb_thesis_roi") or []
    calibration = mem.get_system_state(
        memory_path, key="mlb_thesis_calibration") or []
    return {
        "as_of": board.get("as_of"),
        "games": games,
        "unmatched_props": unmatched,
        # The ranked slate-wide shortlist — today's best soft spots. Same dict
        # objects as the per-game props, so the intel attached above is shared.
        "top_candidates": top,
        "has_board": bool(board),
        "n_props": sum(len(g.get("props") or []) for g in games),
        "n_actionable": n_action,
        "n_theses": sum(len(g.get("theses") or []) for g in games),
        "thesis_winrates": winrates if isinstance(winrates, list) else [],
        "thesis_roi": roi if isinstance(roi, list) else [],
        "thesis_calibration": (calibration if isinstance(calibration, list)
                               else []),
        "scan": scan,
    }


def _attach_prop_intel(games: list, unmatched: list, ledger_path: str) -> None:
    for g in games:
        for prop in g.get("props") or []:
            _enrich_prop(prop, ledger_path)
        for prop in g.get("actionable_props") or []:
            _enrich_prop(prop, ledger_path)
    for prop in unmatched:
        _enrich_prop(prop, ledger_path)


def _enrich_prop(prop: dict, ledger_path: str) -> None:
    mid = prop.get("market_id")
    if not mid:
        return
    feats = led.latest_prediction_features(ledger_path, mid)
    if feats:
        prop["intel"] = enrichment_bullets_from_features(feats)
        prop["validation_ok"] = feats.get("validation_ok")


def _scan_status(memory_path: str) -> dict:
    """Orchestrator phase + last MLB scan for the status bar."""
    phase = act.get_current_phase(memory_path)
    pulse = mem.get_system_state(memory_path, key="dashboard_pulse") or {}
    last_scans = pulse.get("last_scans") or {}
    last_mlb = last_scans.get("mlb")
    interval = None
    detail = phase.get("detail") or {}
    if phase.get("phase") == "idle":
        interval = detail.get("interval_seconds")
    now = time.time()
    return {
        "phase": phase.get("phase"),
        "phase_label": phase.get("label"),
        "phase_summary": phase.get("summary"),
        "phase_color": phase.get("color"),
        "last_scan_at": last_mlb,
        "last_scan_ago": (now - float(last_mlb)) if last_mlb else None,
        "scan_interval_seconds": interval,
        "paused": bool(pulse.get("paused")),
    }
