"""Build the daily marketing packs — the orchestration seam.

Single responsibility: decide WHEN to send and assemble the Discord delivery
specs. The day's posts are organized into BATCHES — the once-a-day scheduled
batch, plus one batch per on-demand (phone-tapped) run. Each batch is a
self-contained thread: its own opener + numbered picks, and later its own
receipts opener + numbered receipts as its games settle. Batches are independent,
so a slow game in one never blocks another's receipts, and each reads as a clearly
separate set. All dedup/state lives in one system_state record, so a pick posts
once and each receipt posts once, even across restarts. Best-effort — every path
degrades to "no specs", never raises.

Reads only: the durable published angles, the per-type track record, settled
receipts, and the sport's live board (only to learn today's earliest tip-off,
so the scheduled batch's once-a-day check starts early enough for a sport with
morning games — see ``_send_hour_ct``). Writes only: its own dedup state. The
niche pumps the returned specs to Discord exactly like its other notifications.
"""

from __future__ import annotations

import logging

from config import cfg_get
from niches.mlb.marketing import brand, copy
from niches.mlb.marketing.selection import (DEFAULT_MIN_CONFIDENCE,
                                            select_marketing_angles)

log = logging.getLogger(__name__)

STATE_KEY = "mlb_marketing_v1"


def _state_key(sport: str) -> str:
    """One sport's marketing dedup-state key. MLB keeps the original."""
    return STATE_KEY if sport == "mlb" else f"{sport}_marketing_v1"


def due_marketing(memory, config, now: float, sport: str = "mlb",
                  structural: dict | None = None) -> list:
    """The marketing specs due this scan (scheduled picks batch once/day + each
    batch's settled receipts). Empty when disabled, not yet time, or nothing new.
    Never raises."""
    if memory is None or not cfg_get(config, "mlb_marketing_enabled", True):
        return []
    try:
        return _build(memory, config, now, sport, structural)
    except Exception:  # noqa: BLE001 — marketing must never touch the scan
        log.exception("mlb marketing: pack build failed")
        return []


def run_now(memory, config, now: float, sport: str = "mlb",
            structural: dict | None = None) -> list:
    """The ON-DEMAND batch (the phone-tapped trigger): pick the best marketable
    angles for the games ABOUT TO START right now (first pitch still ahead), post
    them as their OWN batch (own opener, own receipts later), and register them so
    their receipts follow tonight — independent of the once-daily gate and of
    every other batch. Dedups against everything already posted today, so
    re-tapping never repeats a pick. Always returns at least one message (an
    honest 'nothing yet' note) so a tap is never silent. Never raises."""
    if memory is None or not cfg_get(config, "mlb_marketing_enabled", True):
        return []
    try:
        from core.timefmt import from_epoch, to_central
        date_ct = to_central(from_epoch(now)).date().isoformat()
        state = _load_state(memory, date_ct, sport)
        repo = getattr(memory, "output_feed", None)
        already = _posted_ids(state)
        candidates = [] if repo is None else [
            a for a in repo.angles_for_date(date_ct, sport)
            if _is_upcoming(a, now)
            and int(a.get("angle_id") or 0) not in already]
        picks = _rank(candidates, memory, config, sport, structural)
        if picks:
            state["batches"].append(_new_batch("ondemand", picks))
            specs = _pick_specs(picks, date_ct, "ondemand")
            log.info("mlb marketing: on-demand posted %d picks", len(picks))
        else:
            specs = [_empty_note_spec()]
        _save_state(memory, state, sport)
        return specs
    except Exception:  # noqa: BLE001 — on-demand must never touch the scan
        log.exception("mlb marketing: on-demand run failed")
        return []


# ------------------------------------------------------------ send-hour gate
# Opt-in per sport, via config only — never a sport-name branch in this code.
# A sport with no ``{sport}_marketing_lead_hours`` set (MLB, by default —
# forever, unless someone deliberately opts it in) keeps the exact fixed-hour
# gate. A sport that sets it (WNBA) gets the check pulled EARLIER — never
# later — than the fixed hour when today's live board (read off the niche's
# ``{sport}_live_board``, known the moment the slate loads, long before any
# angle is ready) shows a game tipping off sooner than (fixed hour - lead).
# Adding a later sport (NBA) = one config default, zero code here.
_MIN_SEND_HOUR_CT = 6.0     # never start checking before 6am CT, however early
                           # a slate is — a floor against a bad timestamp.


def _send_hour_ct(memory, config, sport: str) -> float:
    """Today's scheduled-batch send hour for ``sport`` (Central, fractional
    hour-of-day). The fixed default unless ``sport`` opts into the dynamic
    pull (``{sport}_marketing_lead_hours`` set) AND the live board shows an
    earlier tip than the fixed hour minus that lead — never pulled later."""
    fallback = float(cfg_get(config, "mlb_marketing_send_hour_ct", 11))
    lead_hours = cfg_get(config, f"{sport}_marketing_lead_hours", None)
    if lead_hours is None:
        return fallback
    earliest = _earliest_tip_hour_ct(memory, sport)
    if earliest is None:
        return fallback
    return max(_MIN_SEND_HOUR_CT, min(fallback, earliest - float(lead_hours)))


def _earliest_tip_hour_ct(memory, sport: str) -> float | None:
    """Fractional Central hour-of-day of today's earliest game for ``sport``,
    from the ``{sport}_live_board`` state every niche publishes each scan by the
    shared convention — None before the board's warm or empty, so the caller
    falls back to the fixed hour. Never raises."""
    try:
        board = memory.system.get_system_state(f"{sport}_live_board") or {}
    except Exception:  # noqa: BLE001
        return None
    games = board.get("games") if isinstance(board, dict) else None
    if not games:
        return None
    from core.timefmt import from_epoch, to_central
    hours = []
    for g in games:
        epoch = _to_epoch(g.get("game_datetime"))
        if epoch is None:
            continue
        ct = to_central(from_epoch(epoch))
        hours.append(ct.hour + ct.minute / 60.0)
    return min(hours) if hours else None


def _build(memory, config, now: float, sport: str = "mlb",
           structural: dict | None = None) -> list:
    from core.timefmt import from_epoch, to_central
    now_ct = to_central(from_epoch(now))
    date_ct = now_ct.date().isoformat()
    state = _load_state(memory, date_ct, sport)
    specs: list = []

    # --- Scheduled picks batch: once/day. On/after the send hour, fire as soon
    # as it's a real batch (angles across >= min_games), or at the deadline with
    # whatever exists; if nothing's ready yet, post a one-time 'oven warming'
    # heads-up so the channel is never silent (games later publish angles later).
    send_hour = _send_hour_ct(memory, config, sport)
    now_hour = now_ct.hour + now_ct.minute / 60.0 + now_ct.second / 3600.0
    if state["picks_sent_at"] is None and now_hour >= send_hour:
        # Exclude anything already posted (on-demand earlier today) — no repeats.
        picks = _select(memory, config, date_ct, sport, structural,
                        exclude_ids=_posted_ids(state))
        min_games = int(cfg_get(config, "mlb_marketing_min_games", 2))
        deadline = int(cfg_get(config, "mlb_marketing_deadline_hour", 17))
        games = len({p.get("game_pk") for p in picks
                     if p.get("game_pk") is not None})
        if picks and (games >= min_games or now_ct.hour >= deadline):
            state["batches"].append(_new_batch("scheduled", picks))
            specs.extend(_pick_specs(picks, date_ct, "scheduled"))
            state["picks_sent_at"] = now
            log.info("mlb marketing: posted %d scheduled picks for %s",
                     len(picks), date_ct)
        elif not state.get("status_note_sent"):
            specs.append(_status_note_spec(date_ct))
            state["status_note_sent"] = True
            log.info("mlb marketing: posted 'warming up' note for %s", date_ct)

    # --- Receipts: each batch trickles its OWN receipts as its games settle,
    # strictly in order within the batch, with its own receipts opener — so the
    # scheduled set and each on-demand set read as clearly separate threads and
    # never block one another.
    for batch in state["batches"]:
        specs.extend(_batch_receipt_specs(memory, batch, date_ct, config, now_ct))

    _save_state(memory, state, sport)
    return specs


# ------------------------------------------------------------------ selection
def _select(memory, config, date_ct: str, sport: str = "mlb",
            structural: dict | None = None, exclude_ids=()) -> list:
    repo = getattr(memory, "output_feed", None)
    if repo is None:
        return []
    exclude = set(exclude_ids or ())
    candidates = [a for a in repo.angles_for_date(date_ct, sport)
                  if int(a.get("angle_id") or 0) not in exclude]
    return _rank(candidates, memory, config, sport, structural)


def _rank(candidates: list, memory, config, sport: str = "mlb",
          structural: dict | None = None) -> list:
    """Apply the marketing selection (type-strength × quality, per-game spread)
    with the configured knobs — the one place both the scheduled and on-demand
    paths choose their batch."""
    return select_marketing_angles(
        candidates, _type_scores(memory, sport, structural),
        batch_size=int(cfg_get(config, "mlb_marketing_batch_size", 3)),
        per_game_cap=int(cfg_get(config, "mlb_marketing_per_game_cap", 4)),
        per_type_cap=int(cfg_get(config, "mlb_marketing_per_type_cap", 4)),
        min_confidence=float(cfg_get(config, "mlb_marketing_min_confidence",
                                     DEFAULT_MIN_CONFIDENCE)),
        prime_only=bool(cfg_get(config, "mlb_marketing_prime_only", False)))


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


def _type_scores(memory, sport: str = "mlb",
                 structural: dict | None = None) -> dict:
    """Per-type marketing weight — the 'we've been better at strikeouts' signal
    (bet_priority blended with realized ROI/calibration). ``structural`` is the
    sport's own prior profile (MLB's defaults when None); the ledger resolves
    by the {sport}_thesis convention."""
    try:
        from bet_priority import score_bet_types
        repo = getattr(memory, f"{sport}_thesis", None)
        if repo is None:
            return score_bet_types(structural=structural)
        return score_bet_types(roi_rows=repo.type_roi(),
                               calibration_rows=repo.type_calibration(),
                               structural=structural)
    except Exception:  # noqa: BLE001 — fall back to structural priors
        log.exception("marketing: type scoring failed (%s)", sport)
        try:
            from bet_priority import score_bet_types
            return score_bet_types(structural=structural)
        except Exception:  # noqa: BLE001
            return {}


# --------------------------------------------------------------- batch helpers
def _new_batch(kind: str, picks: list) -> dict:
    """A fresh batch record for a just-posted set of picks."""
    return {
        "kind": kind,
        "angle_ids": [int(a["angle_id"]) for a in picks
                      if a.get("angle_id") is not None],
        "receipts_opener_sent": False,
        "receipts_sent": [],
    }


def _posted_ids(state: dict) -> set:
    """Every angle_id posted today across all batches — the dedup set."""
    out: set = set()
    for batch in state["batches"]:
        out.update(int(a) for a in batch["angle_ids"])
    return out


# -------------------------------------------------------------- spec builders
# The thread is delivered as PLAIN-TEXT Discord messages (not embeds) so a phone
# can copy them: a code block in message content shows a mobile copy button, an
# embed can't be copied. A batch's thread = one OPENER (the hero hook + the single
# mascot image prompt) then one reply per pick (text only), numbered i/n WITHIN
# the batch. Its receipts later print the SAME i/n.
def _pick_specs(picks: list, date_ct: str, kind: str) -> list:
    n = len(picks)
    lead = ("📣 ON-DEMAND OPENER — post this first, then the picks as replies 👇"
            if kind == "ondemand"
            else "📣 THREAD OPENER — post this first, then the picks as replies 👇")
    specs = _opener_specs(lead, copy.render_opener(picks, date_ct=date_ct))
    for i, angle in enumerate(picks, 1):
        rendered = copy.render_pick(angle, date_ct=date_ct, index=i, total=n)
        label = (f"🧁 Angle {i}/{n} — {angle.get('away_team') or '?'} @ "
                 f"{angle.get('home_team') or '?'}")
        specs.append(_content_spec(_reply_body(label, rendered)))
    return specs


def _batch_receipt_specs(memory, batch: dict, date_ct: str, config,
                         now_ct) -> list:
    """One batch's settled receipts: post the leading run of settled results IN
    ORDER and STOP at the first not-settled yet, so a later receipt never jumps
    an earlier one. The first result triggers this batch's own receipts opener.
    After the late-night cutoff, a still-unsettled pick (a postponed game) is
    skipped rather than blocking the rest forever."""
    repo = getattr(memory, "output_feed", None)
    if repo is None:
        return []
    sent = set(int(a) for a in batch["receipts_sent"])
    pending = [aid for aid in batch["angle_ids"] if int(aid) not in sent]
    if not pending:
        return []
    results = {int(r["angle_id"]): r for r in repo.results_for_angles(pending)
               if r.get("angle_id") is not None}
    cutoff = int(cfg_get(config, "mlb_marketing_receipts_cutoff_hour", 23))
    skip_stuck = now_ct.hour >= cutoff
    to_post: list = []
    for aid in pending:                    # in batch (index) order
        if int(aid) in results:
            to_post.append(aid)
        elif skip_stuck:
            continue                       # postponed — don't block the rest
        else:
            break                          # hold order: wait for this one
    if not to_post:
        return []
    specs: list = []
    n = len(batch["angle_ids"])
    if not batch.get("receipts_opener_sent"):
        angles = [repo.get_angle(int(a)) for a in batch["angle_ids"]]
        angles = [a for a in angles if a]
        lead = ("📣 ON-DEMAND RECEIPTS OPENER — post this first, then the results "
                "as replies 👇" if batch["kind"] == "ondemand"
                else "📣 RECEIPTS OPENER — post this first, then the results as "
                "replies 👇")
        specs.extend(_opener_specs(
            lead, copy.render_receipts_opener(angles, date_ct=date_ct)))
        batch["receipts_opener_sent"] = True
    for aid in to_post:
        angle = repo.get_angle(int(aid))
        if angle is None:
            batch["receipts_sent"].append(int(aid))
            continue
        index = batch["angle_ids"].index(int(aid)) + 1
        rendered = copy.render_receipt(angle, results[int(aid)], date_ct=date_ct,
                                       index=index, total=n)
        mark = "✓ cashed" if rendered["won"] else "✗ no cash"
        specs.append(_content_spec(
            _reply_body(f"🧾 Receipt {index}/{n} — {mark}", rendered)))
        batch["receipts_sent"].append(int(aid))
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


# ------------------------------------------------------------------ state
def _load_state(memory, date_ct: str, sport: str = "mlb") -> dict:
    try:
        raw = memory.system.get_system_state(_state_key(sport))
    except Exception:  # noqa: BLE001
        raw = None
    if isinstance(raw, dict) and raw.get("date_ct") == date_ct:
        if "batches" in raw:
            return _normalize_v2(raw, date_ct)
        return _migrate_v1(raw, date_ct)      # today's in-flight v1 state
    return {"date_ct": date_ct, "picks_sent_at": None,
            "status_note_sent": False, "batches": []}


def _normalize_v2(raw: dict, date_ct: str) -> dict:
    batches = []
    for b in raw.get("batches") or []:
        if not isinstance(b, dict):
            continue
        batches.append({
            "kind": str(b.get("kind") or "scheduled"),
            "angle_ids": [int(a) for a in (b.get("angle_ids") or [])],
            "receipts_opener_sent": bool(b.get("receipts_opener_sent")),
            "receipts_sent": [int(a) for a in (b.get("receipts_sent") or [])],
        })
    return {
        "date_ct": date_ct,
        "picks_sent_at": raw.get("picks_sent_at"),
        "status_note_sent": bool(raw.get("status_note_sent")),
        "batches": batches,
    }


def _migrate_v1(raw: dict, date_ct: str) -> dict:
    """Wrap a pre-batch (v1) same-day state into batches so today's already-posted
    picks still get their receipts. Splits the flat ``selected`` list into batches
    by each pick's recorded ``total`` (5 for the scheduled set, 12 for an
    on-demand set), preserving order — so the two sets stay distinct."""
    selected = [int(a) for a in (raw.get("selected") or [])]
    labels = raw.get("labels") or {}
    receipts_sent = set(int(a) for a in (raw.get("receipts_sent") or []))
    opener_already = bool(raw.get("receipts_opener_sent"))
    groups: dict = {}
    order: list = []
    for aid in selected:
        entry = labels.get(str(aid))
        total = (int(entry[1]) if isinstance(entry, (list, tuple))
                 and len(entry) == 2 else len(selected))
        if total not in groups:
            groups[total] = []
            order.append(total)
        groups[total].append(aid)
    batches = []
    for i, total in enumerate(order):
        aids = groups[total]
        batches.append({
            "kind": "scheduled" if i == 0 else "ondemand",
            "angle_ids": aids,
            # If a shared v1 receipts opener already went out, don't re-open per
            # batch; otherwise let each batch open its own thread.
            "receipts_opener_sent": opener_already,
            "receipts_sent": [a for a in aids if a in receipts_sent],
        })
    return {
        "date_ct": date_ct,
        "picks_sent_at": raw.get("picks_sent_at"),
        "status_note_sent": bool(raw.get("status_note_sent")),
        "batches": batches,
    }


def _save_state(memory, state: dict, sport: str = "mlb") -> None:
    try:
        memory.system.set_system_state(_state_key(sport), state)
    except Exception:  # noqa: BLE001 — dedup state is best-effort
        log.exception("mlb marketing: state save failed")
