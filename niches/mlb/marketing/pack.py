"""Build the daily marketing packs — the orchestration seam.

Single responsibility: decide WHEN to send and assemble the Discord delivery
specs. Once per day (after the configured CT hour) it selects the picks batch and
emits a header + one copy-paste card per pick; through the evening it emits a
receipt card for each posted pick as its game settles. All dedup/state lives in
one system_state record, so a pick posts once and each receipt posts once, even
across restarts. Best-effort — every path degrades to "no specs", never raises.

Reads only: the durable published angles, the per-type track record, settled
receipts. Writes only: its own dedup state. The niche pumps the returned specs to
Discord exactly like its other notifications.
"""

from __future__ import annotations

import logging

from config import cfg_get
from niches.mlb.marketing import brand, copy
from niches.mlb.marketing.selection import (DEFAULT_MIN_CONFIDENCE,
                                            select_marketing_angles)

log = logging.getLogger(__name__)

STATE_KEY = "mlb_marketing_v1"
_PINK = 0xEC4899          # brand hot-pink
_GREEN = 0x2ECC71         # cashed
_BLUSH = 0xF7A8C4         # no-cash (soft, not harsh)


def due_marketing(memory, config, now: float) -> list:
    """The marketing specs due this scan (picks pack once/day + settled receipts).
    Empty when disabled, not yet time, or nothing new. Never raises."""
    if memory is None or not cfg_get(config, "mlb_marketing_enabled", True):
        return []
    try:
        return _build(memory, config, now)
    except Exception:  # noqa: BLE001 — marketing must never touch the scan
        log.exception("mlb marketing: pack build failed")
        return []


def _build(memory, config, now: float) -> list:
    from core.timefmt import from_epoch, to_central
    now_ct = to_central(from_epoch(now))
    date_ct = now_ct.date().isoformat()
    state = _load_state(memory, date_ct)
    specs: list = []

    # --- Picks pack: once/day, after the configured CT hour -------------------
    send_hour = int(cfg_get(config, "mlb_marketing_send_hour_ct", 11))
    if state["picks_sent_at"] is None and now_ct.hour >= send_hour:
        picks = _select(memory, config, date_ct)
        if picks:
            specs.extend(_pick_specs(picks, date_ct))
            state["selected"] = [int(a["angle_id"]) for a in picks
                                 if a.get("angle_id") is not None]
            state["picks_sent_at"] = now
            log.info("mlb marketing: posted %d picks for %s",
                     len(picks), date_ct)

    # --- Receipts: trickle as each posted pick settles ------------------------
    pending = [aid for aid in state["selected"]
               if aid not in state["receipts_sent"]]
    if pending:
        specs.extend(_receipt_specs(memory, pending, state, date_ct))

    _save_state(memory, state)
    return specs


# ------------------------------------------------------------------ selection
def _select(memory, config, date_ct: str) -> list:
    repo = getattr(memory, "output_feed", None)
    if repo is None:
        return []
    candidates = repo.angles_for_date(date_ct)
    return select_marketing_angles(
        candidates, _type_scores(memory),
        batch_size=int(cfg_get(config, "mlb_marketing_batch_size", 12)),
        per_game_cap=int(cfg_get(config, "mlb_marketing_per_game_cap", 4)),
        min_confidence=float(cfg_get(config, "mlb_marketing_min_confidence",
                                     DEFAULT_MIN_CONFIDENCE)))


def _type_scores(memory) -> dict:
    """Per-type marketing weight — the 'we've been better at strikeouts' signal
    (bet_priority blended with realized ROI/calibration). Structural priors when
    the ledger isn't wired."""
    try:
        from bet_priority import score_bet_types
        repo = getattr(memory, "mlb_thesis", None)
        if repo is None:
            return score_bet_types()
        return score_bet_types(roi_rows=repo.type_roi(),
                               calibration_rows=repo.type_calibration())
    except Exception:  # noqa: BLE001 — fall back to structural priors
        log.exception("mlb marketing: type scoring failed")
        try:
            from bet_priority import score_bet_types
            return score_bet_types()
        except Exception:  # noqa: BLE001
            return {}


# -------------------------------------------------------------- spec builders
def _pick_specs(picks: list, date_ct: str) -> list:
    n = len(picks)
    header = {
        "title": f"🧁 {brand.NAME} — today's batch ({n} pick{'s' if n != 1 else ''})",
        "description": (
            "Fresh marketing batch for X, ready to copy~\n"
            "For each card below: tap-copy the **X post**, tap-copy the **Gemini "
            "image prompt**, generate the pic, and post. Receipts drop here "
            "tonight as games settle. Pick whichever ones you like 🧁"),
        "color": _PINK,
    }
    specs = [{"embed": header, "priority": None, "marketing": True}]
    for i, angle in enumerate(picks, 1):
        rendered = copy.render_pick(angle, date_ct=date_ct)
        title = (f"🧁 Pick {i}/{n} — "
                 f"{angle.get('away_team') or '?'} @ "
                 f"{angle.get('home_team') or '?'}")
        specs.append({"embed": _copy_embed(title, rendered, _PINK,
                                           angle.get("game_pk")),
                      "priority": None, "marketing": True})
    return specs


def _receipt_specs(memory, pending: list, state: dict, date_ct: str) -> list:
    repo = getattr(memory, "output_feed", None)
    if repo is None:
        return []
    results = {int(r["angle_id"]): r for r in repo.results_for_angles(pending)
               if r.get("angle_id") is not None}
    specs: list = []
    for aid in pending:
        result = results.get(int(aid))
        if result is None:
            continue                       # not settled yet — wait
        angle = repo.get_angle(int(aid))
        if angle is None:
            state["receipts_sent"].append(int(aid))
            continue
        rendered = copy.render_receipt(angle, result, date_ct=date_ct)
        title = ("🧾 Receipt — ✓ cashed" if rendered["won"]
                 else "🧾 Receipt — ✗ no cash")
        color = _GREEN if rendered["won"] else _BLUSH
        specs.append({"embed": _copy_embed(title, rendered, color,
                                           angle.get("game_pk")),
                      "priority": None, "marketing": True})
        state["receipts_sent"].append(int(aid))
    return specs


def _copy_embed(title: str, rendered: dict, color: int, game_pk) -> dict:
    """A card with two tap-to-copy fenced blocks: the X post and the Gemini image
    prompt, plus the site link — the whole 'copy and post' unit in one message."""
    desc = (
        "**📋 X post — tap to copy**\n"
        f"```\n{rendered['x_text']}\n```\n"
        "**🎨 Gemini image prompt — tap to copy**\n"
        f"```\n{rendered['image_prompt']}\n```\n"
        f"🔗 {brand.SITE_URL}" + (f" · game {game_pk}" if game_pk else ""))
    return {"title": str(title)[:256], "description": desc[:4000], "color": color}


# ------------------------------------------------------------------ state
def _load_state(memory, date_ct: str) -> dict:
    try:
        raw = memory.system.get_system_state(STATE_KEY)
    except Exception:  # noqa: BLE001
        raw = None
    if isinstance(raw, dict) and raw.get("date_ct") == date_ct:
        return {
            "date_ct": date_ct,
            "picks_sent_at": raw.get("picks_sent_at"),
            "selected": [int(a) for a in (raw.get("selected") or [])],
            "receipts_sent": [int(a) for a in (raw.get("receipts_sent") or [])],
        }
    # New day (or first run) — fresh state.
    return {"date_ct": date_ct, "picks_sent_at": None,
            "selected": [], "receipts_sent": []}


def _save_state(memory, state: dict) -> None:
    try:
        memory.system.set_system_state(STATE_KEY, state)
    except Exception:  # noqa: BLE001 — dedup state is best-effort
        log.exception("mlb marketing: state save failed")
