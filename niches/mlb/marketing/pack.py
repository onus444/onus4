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


def run_now(memory, config, now: float) -> list:
    """The ON-DEMAND batch (the phone-tapped trigger): pick the best marketable
    angles for the games ABOUT TO START right now (first pitch still ahead),
    post them, and register them so their receipts follow tonight — independent
    of the once-daily gate. Dedups against everything already posted today, so
    re-tapping never repeats a pick. Always returns at least one message (an
    honest 'nothing yet' note) so a tap is never silent. Never raises."""
    if memory is None or not cfg_get(config, "mlb_marketing_enabled", True):
        return []
    try:
        from core.timefmt import from_epoch, to_central
        date_ct = to_central(from_epoch(now)).date().isoformat()
        state = _load_state(memory, date_ct)
        already = set(state["selected"])
        repo = getattr(memory, "output_feed", None)
        candidates = [] if repo is None else [
            a for a in repo.angles_for_date(date_ct)
            if _is_upcoming(a, now)
            and int(a.get("angle_id") or 0) not in already]
        picks = _rank(candidates, memory, config)
        if picks:
            specs = _pick_specs(picks, date_ct, state["labels"], on_demand=True)
            state["selected"].extend(int(a["angle_id"]) for a in picks
                                     if a.get("angle_id") is not None)
            log.info("mlb marketing: on-demand posted %d picks", len(picks))
        else:
            specs = [_empty_note_spec()]
        _save_state(memory, state)
        return specs
    except Exception:  # noqa: BLE001 — on-demand must never touch the scan
        log.exception("mlb marketing: on-demand run failed")
        return []


def _build(memory, config, now: float) -> list:
    from core.timefmt import from_epoch, to_central
    now_ct = to_central(from_epoch(now))
    date_ct = now_ct.date().isoformat()
    state = _load_state(memory, date_ct)
    specs: list = []

    # --- Picks pack: once/day. On/after the send hour, fire as soon as it's a
    # real batch (angles across >= min_games), or at the deadline with whatever
    # exists; if nothing's ready yet, post a one-time 'oven warming' heads-up so
    # the channel is never silent (games later in the day publish angles later).
    send_hour = int(cfg_get(config, "mlb_marketing_send_hour_ct", 11))
    if state["picks_sent_at"] is None and now_ct.hour >= send_hour:
        # Exclude anything already posted on-demand earlier today (no repeats).
        picks = _select(memory, config, date_ct,
                        exclude_ids=set(state["selected"]))
        min_games = int(cfg_get(config, "mlb_marketing_min_games", 2))
        deadline = int(cfg_get(config, "mlb_marketing_deadline_hour", 17))
        games = len({p.get("game_pk") for p in picks
                     if p.get("game_pk") is not None})
        if picks and (games >= min_games or now_ct.hour >= deadline):
            specs.extend(_pick_specs(picks, date_ct, state["labels"]))
            state["selected"].extend(int(a["angle_id"]) for a in picks
                                     if a.get("angle_id") is not None)
            state["picks_sent_at"] = now
            log.info("mlb marketing: posted %d picks for %s",
                     len(picks), date_ct)
        elif not state.get("status_note_sent"):
            specs.append(_status_note_spec(date_ct))
            state["status_note_sent"] = True
            log.info("mlb marketing: posted 'warming up' note for %s", date_ct)

    # --- Receipts: TRICKLE as games settle, but strictly IN ORDER — post the
    # next receipt only when it and everything before it is ready, so they come
    # out early yet never out of sequence.
    pending = [aid for aid in state["selected"]
               if aid not in state["receipts_sent"]]
    if pending:
        specs.extend(_receipt_specs(memory, pending, state, date_ct,
                                    config, now_ct))

    _save_state(memory, state)
    return specs


# ------------------------------------------------------------------ selection
def _select(memory, config, date_ct: str, exclude_ids=()) -> list:
    repo = getattr(memory, "output_feed", None)
    if repo is None:
        return []
    exclude = set(exclude_ids or ())
    candidates = [a for a in repo.angles_for_date(date_ct)
                  if int(a.get("angle_id") or 0) not in exclude]
    return _rank(candidates, memory, config)


def _rank(candidates: list, memory, config) -> list:
    """Apply the marketing selection (type-strength × quality, per-game spread)
    with the configured knobs — the one place both the scheduled and on-demand
    paths choose their batch."""
    return select_marketing_angles(
        candidates, _type_scores(memory),
        batch_size=int(cfg_get(config, "mlb_marketing_batch_size", 12)),
        per_game_cap=int(cfg_get(config, "mlb_marketing_per_game_cap", 4)),
        per_type_cap=int(cfg_get(config, "mlb_marketing_per_type_cap", 4)),
        min_confidence=float(cfg_get(config, "mlb_marketing_min_confidence",
                                     DEFAULT_MIN_CONFIDENCE)))


def _is_upcoming(angle: dict, now: float) -> bool:
    """Whether a game is still ABOUT TO START (first pitch ahead of now) — the
    'games about to come out' filter for the on-demand batch. Lenient: an
    unparseable/absent first pitch is included rather than lost."""
    epoch = _to_epoch(angle.get("first_pitch"))
    return epoch is None or epoch > now


def _to_epoch(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    import datetime
    try:
        return datetime.datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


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
# The thread is delivered as PLAIN-TEXT Discord messages (not embeds) so a phone
# can copy them: a code block in message content shows a mobile copy button, an
# embed can't be copied. A day's thread = one OPENER (the hero hook + the single
# mascot image prompt) then one reply per pick (text only). ``labels`` records
# each pick's ``[index, total]`` so its receipt prints the SAME number.
def _pick_specs(picks: list, date_ct: str, labels: dict,
                on_demand: bool = False) -> list:
    n = len(picks)
    lead = ("📣 ON-DEMAND OPENER — post this first, then the picks as replies 👇"
            if on_demand
            else "📣 THREAD OPENER — post this first, then the picks as replies 👇")
    specs = _opener_specs(lead, copy.render_opener(picks, date_ct=date_ct))
    for i, angle in enumerate(picks, 1):
        aid = angle.get("angle_id")
        if aid is not None:
            labels[str(int(aid))] = [i, n]
        rendered = copy.render_pick(angle, date_ct=date_ct, index=i, total=n)
        label = (f"🧁 Angle {i}/{n} — {angle.get('away_team') or '?'} @ "
                 f"{angle.get('home_team') or '?'}")
        specs.append(_content_spec(_reply_body(label, rendered)))
    return specs


def _receipt_specs(memory, pending: list, state: dict, date_ct: str,
                   config, now_ct) -> list:
    repo = getattr(memory, "output_feed", None)
    if repo is None:
        return []
    results = {int(r["angle_id"]): r for r in repo.results_for_angles(pending)
               if r.get("angle_id") is not None}
    # In-order trickle: post the leading run of settled receipts and STOP at the
    # first one not settled yet, so a later-numbered receipt never jumps ahead of
    # an earlier one. After the late-night cutoff, skip a still-unsettled pick
    # (a postponed game) rather than letting it block the rest forever.
    cutoff = int(cfg_get(config, "mlb_marketing_receipts_cutoff_hour", 23))
    skip_stuck = now_ct.hour >= cutoff
    to_post: list = []
    for aid in pending:                    # pending is in index order
        if int(aid) in results:
            to_post.append(aid)
        elif skip_stuck:
            continue                       # postponed — don't block the rest
        else:
            break                          # hold order: wait for this one
    if not to_post:
        return []
    specs: list = []
    # The receipts thread gets its own opener ONCE, when the first result posts.
    if not state.get("receipts_opener_sent"):
        day_picks = [repo.get_angle(int(a)) for a in state.get("selected", [])]
        day_picks = [a for a in day_picks if a]
        specs.extend(_opener_specs(
            "📣 RECEIPTS OPENER — post this first, then the results as replies 👇",
            copy.render_receipts_opener(day_picks, date_ct=date_ct)))
        state["receipts_opener_sent"] = True
    for aid in to_post:
        angle = repo.get_angle(int(aid))
        if angle is None:
            state["receipts_sent"].append(int(aid))
            continue
        index, total = _label_for(state, aid)
        rendered = copy.render_receipt(angle, results[int(aid)], date_ct=date_ct,
                                       index=index, total=total)
        mark = "✓ cashed" if rendered["won"] else "✗ no cash"
        specs.append(_content_spec(
            _reply_body(f"🧾 Receipt {index}/{total} — {mark}", rendered)))
        state["receipts_sent"].append(int(aid))
    return specs


def _empty_note_spec() -> dict:
    """The on-demand 'nothing bakeable yet' reply, so a tap is never silent."""
    return _content_spec(
        f"🧁 **{brand.NAME} — nothing fresh yet**\n"
        "no marketable picks for the games starting soon right now~ the oven's "
        "still warming (lineups / angles firming up). tap again in a bit uwu 🧁")


def _status_note_spec(date_ct: str) -> dict:
    """The once-a-day 'oven's still warming' heads-up posted at the send hour when
    the day's angles aren't published yet (games are later) — so the channel says
    something while the real batch waits for angles."""
    return _content_spec(brand.choose(brand.STATUS_NOTES, date_ct, "status"))


def _opener_specs(lead: str, opener: dict) -> list:
    """The hero opener as TWO copyable messages: the hook tweet, then its one
    mascot image prompt (kept separate so each copies cleanly and neither is
    truncated). Both marketing-flagged."""
    return [
        _content_spec(f"{lead}\n```\n{opener['x_text']}\n```"),
        _content_spec("🎨 opener image prompt — mascots + your real angles "
                      f"(the ONLY image today)\n```\n{opener['image_prompt']}\n```"),
    ]


def _reply_body(label: str, rendered: dict) -> str:
    """One reply message: a label + the tweet in a code block (mobile copy
    button). Text only — the thread's single image lives on the opener."""
    return f"{label}\n```\n{rendered['x_text']}\n```"


def _content_spec(content: str) -> dict:
    return {"content": content[:2000], "priority": None, "marketing": True}


def _label_for(state: dict, angle_id) -> tuple:
    """The ``(index, total)`` a pick was posted with — so its receipt prints the
    same number. Falls back to ``(1, 1)`` for a pick with no recorded label."""
    entry = (state.get("labels") or {}).get(str(int(angle_id)))
    if isinstance(entry, (list, tuple)) and len(entry) == 2:
        return int(entry[0]), int(entry[1])
    return 1, 1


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
            "labels": dict(raw.get("labels") or {}),
            "receipts_opener_sent": bool(raw.get("receipts_opener_sent")),
            "status_note_sent": bool(raw.get("status_note_sent")),
        }
    # New day (or first run) — fresh state.
    return {"date_ct": date_ct, "picks_sent_at": None, "selected": [],
            "receipts_sent": [], "labels": {}, "receipts_opener_sent": False,
            "status_note_sent": False}


def _save_state(memory, state: dict) -> None:
    try:
        memory.system.set_system_state(STATE_KEY, state)
    except Exception:  # noqa: BLE001 — dedup state is best-effort
        log.exception("mlb marketing: state save failed")
