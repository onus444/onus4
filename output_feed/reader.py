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

from core.slate_status import status_of as slate_status_of
from output_feed.schema import (DISCLAIMER, FEED_VERSION, angle_view,
                                result_view)


def build_feed(memory, board: dict | None = None,
               scan_interval_seconds: float | None = None,
               now_fn=time.time, sport: str = "mlb") -> dict:
    """The current feed document (contract v1) for ONE sport. Every block
    degrades to empty rather than raising — a partially-warm engine still
    produces a valid feed.

    ``sport`` selects which niche's stores the document is assembled from, by
    the shared naming convention every sport follows: the board under
    ``{sport}_live_board``, throughput under ``{sport}_angle_metrics``, the
    graded ledger at ``memory.{sport}_thesis``, and the durable angle/receipt
    rows tagged ``sport``. The default ('mlb') produces exactly the document v1
    consumers have always read, plus the additive ``sport`` field."""
    board = board if board is not None else _stored_board(memory, sport)
    date_ct = _today_ct()
    # Assemble the two shipped arrays FIRST, then derive the throughput game/angle
    # counters from exactly these — so throughput can never contradict the game
    # list in the same document (the counters are consistent by construction).
    games = [_free_game_view(g, memory)
             for g in (board or {}).get("games") or []]
    angles = _published_angles(memory, date_ct, sport)
    epoch = _current_epoch(memory, sport)
    return {
        "feed_version": FEED_VERSION,
        "sport": sport,
        # The model epoch this document reflects (None for a sport that hasn't
        # declared one, e.g. MLB) — the site labels the track record 'since the
        # [upgrade]' and can segment older receipts out.
        "model_epoch": epoch,
        "generated_at": now_fn(),
        "date_ct": date_ct,
        "disclaimer": DISCLAIMER,
        "scan": _scan_block(board, scan_interval_seconds),
        # Whether the slate behind ``games`` was actually READ — the shared rule
        # owns the classification and the absent-means-OK default.
        "slate_status": slate_status_of(board),
        "slate_error": (board or {}).get("slate_error"),
        "throughput": _throughput(memory, games, angles, sport),
        "games": games,
        "angles": angles,
        "results": _recent_results(memory, sport=sport),
        "track_record": _track_record(memory, sport, epoch),
        "bet_type_predictability": _predictability(memory, sport),
        # Platform-wide cumulative totals for the marketing stat bar — the SAME
        # object on every sport's feed (all sports, all time), monotonic. A
        # read-only computation: it never mutates state (the scan's write path
        # advances the high-water mark).
        "platform_stats": _platform_stats(memory, now_fn),
    }


def _platform_stats(memory, now_fn) -> dict:
    """The cumulative platform totals object (real, monotonic, cross-sport).
    Degrades to just the freshness label when nothing is countable yet."""
    from output_feed.platform_stats import UPDATED_LABEL, platform_stats
    try:
        return platform_stats(memory, now_fn=now_fn)
    except Exception:  # noqa: BLE001 — the bar degrades to the label alone
        return {"updated_label": UPDATED_LABEL}


def _current_epoch(memory, sport: str):
    """The sport's current model epoch, published to system_state by its niche
    (``{sport}_model_epoch``). None when the sport declares none — the track
    record then reads across all epochs, exactly as before."""
    try:
        return memory.system.get_system_state(f"{sport}_model_epoch")
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ internals
def _today_ct() -> str:
    from core.timefmt import now_utc, to_central
    return to_central(now_utc()).date().isoformat()


def _stored_board(memory, sport: str = "mlb") -> dict:
    try:
        raw = memory.system.get_system_state(f"{sport}_live_board") or {}
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def _scan_block(board: dict | None, scan_interval_seconds) -> dict:
    """The live-cadence indicator ('last scanned Xm ago / next in Ym')."""
    return {
        "last_scan_at": (board or {}).get("as_of"),
        "scan_interval_seconds": scan_interval_seconds,
    }


def _throughput(memory, games: list, angles: list,
                sport: str = "mlb") -> dict:
    """The free-tier angle-throughput summary. The game/angle counters are
    derived HERE from the same ``games``/``angles`` shipped in this document, so
    they can never contradict the game list. The scan-only fields (gate
    suppressions, thin-enrichment rate, cached count) are carried over from the
    per-scan snapshot the niche published. Empty when neither is available."""
    try:
        raw = memory.system.get_system_state(f"{sport}_angle_metrics") or {}
    except Exception:  # noqa: BLE001
        raw = {}
    stored = raw if isinstance(raw, dict) else {}
    return _reconcile_throughput(stored, games, angles)


def _reconcile_throughput(stored: dict, games: list, angles: list) -> dict:
    """Overlay the game/angle counters — computed from the feed's own
    ``games``/``angles`` — onto the scan-time snapshot's remaining fields. Pure;
    the single place the throughput block is made self-consistent.

    ``games_in_window`` is the non-final games actively worked (so
    ``games_in_window + games_finalized == len(games)``); ``games_with_angles``
    are games with at least one active angle; ``games_no_angles`` are non-final
    games the engine has definitively cleared as 'no angles';
    ``angles_published_today`` is the angle rows shipped in this document."""
    games = games or []
    angles = angles or []
    finalized = sum(1 for g in games if g.get("state") == "final")
    in_window = len(games) - finalized
    with_angles = sum(1 for g in games if (g.get("n_angles") or 0) > 0)
    no_angles = sum(1 for g in games
                    if g.get("state") != "final"
                    and g.get("angles_status") == "empty")
    published_today = len(angles)
    out = dict(stored)
    out.update({
        "games_in_window": in_window,
        "games_with_angles": with_angles,
        "games_no_angles": no_angles,
        "games_finalized": finalized,
        "angles_published_today": published_today,
        # In-window games but nothing published is the honest 'empty cycle' bit.
        "empty_cycle": bool(in_window > 0 and with_angles == 0
                            and published_today == 0),
    })
    return out


def _free_game_view(game: dict, memory=None) -> dict:
    """One game's free-tier entry: who plays, when, the starters, the
    plain-language 'what we've gathered' bullets — and how many published
    angles it supports (the tease), never the angles themselves.

    ``purchasable`` is the one boolean the consumer renders its unlock button
    off: this game has published angles to sell right now — TRUE the moment an
    honest angle exists, whether that's an early ``preliminary`` call or the
    confirmed ``final`` one (sourced from the durable published-angles record,
    the true 'what have we published' signal). ``stage`` tells the consumer which
    it is; ``pending`` says what a still-preliminary game is waiting on;
    ``invalidated_angle_ids`` lists any published angle since struck dead (e.g. a
    scratched starter) so a buyer is shown the honest update. ``results_available``
    says the game has settled receipts to show (the post-game trust view)."""
    pk = game.get("game_pk")
    summary = _published_summary(memory, pk)
    theses = game.get("theses") or []
    if summary["known"]:
        purchasable = summary["purchasable"]
        n_angles = summary["n_active"]
    else:   # durable store not wired — fall back to the board's ready signal
        purchasable = bool(game.get("theses_status") == "ready" and theses)
        n_angles = len(theses)
    return {
        "game_pk": pk,
        "home_team": game.get("home_team"),
        "away_team": game.get("away_team"),
        "first_pitch": game.get("game_datetime"),
        # When angles become publishable for this game (first pitch minus the
        # sport's delivery lead), or None when it can't be computed. Lets the
        # consumer say "angles post at 8:10" instead of an open-ended wait —
        # without hardcoding a lead that would drift from the engine's.
        "angles_open_at": game.get("angles_open_at"),
        "state": game.get("state"),
        "home_pitcher": game.get("home_pitcher"),
        "away_pitcher": game.get("away_pitcher"),
        "intel": game.get("intel") or [],
        "n_angles": n_angles,
        # The confirmed / early split (real integers when the durable store is
        # wired, else None → the site falls back to n_angles). Lead the card
        # with n_confirmed so a big pre-tip number reads honestly.
        "n_confirmed": summary["n_confirmed"],
        "n_early": summary["n_early"],
        # The ONE honest "picks" count the slate shows: priced, non-pass,
        # non-skip, non-voided — equals the featured cards the game page
        # renders. None when the durable store isn't wired (site falls back to
        # n_confirmed / n_angles).
        "n_featured": summary["n_featured"],
        "angles_status": game.get("theses_status"),
        "angles_reason": game.get("theses_reason"),
        "purchasable": purchasable,
        "stage": summary["stage"],
        "pending": summary["pending"],
        "invalidated_angle_ids": summary["invalidated"],
        # Postponed metadata (present/meaningful only when state == 'postponed';
        # None otherwise) — the niche stamps these where it detects the state.
        "postponed_reason": game.get("postponed_reason"),
        "postponed_at": game.get("postponed_at"),
        "results_available": _has_results(memory, pk),
    }


def _published_summary(memory, game_pk) -> dict:
    """Roll up a game's durable published angles into the free-tier badges:
    whether it's purchasable, how many ACTIVE (non-invalidated) angles it has,
    the game-level stage (``preliminary`` if ANY active angle is still an early
    call, else ``final``), what a still-preliminary game is pending, and the ids
    of any angles since invalidated. ``known`` is False when the store isn't
    wired, so the caller can fall back to the board's older signal."""
    unknown = {"known": False, "purchasable": False, "n_active": 0,
               "n_confirmed": None, "n_early": None, "n_featured": None,
               "stage": None, "pending": [], "invalidated": []}
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or game_pk is None:
        return unknown
    try:
        rows = repo.angles_for_game(game_pk)
    except Exception:  # noqa: BLE001 — a read hiccup falls back to the board
        return unknown
    active = [r for r in rows if not r.get("invalidated")]
    stages = {(r.get("stage") or "final") for r in active}
    stage = ("preliminary" if "preliminary" in stages
             else "final" if "final" in stages else None)
    pending = sorted({p for r in active for p in _row_pending(r)})
    invalidated = [r.get("angle_id") for r in rows if r.get("invalidated")]
    # Split active angles into market-CONFIRMED (a real line calibrated/firmed
    # them) vs EARLY reads (model read, no line yet), so the site can lead with
    # the confirmed count instead of a big pre-tip early-read number. Invariant:
    # n_confirmed + n_early == n_active.
    confirmed = sum(1 for r in active if _is_confirmed(r))
    # The ONE honest "picks" count: real, priced picks we stand behind — the
    # exact set the site renders as cards. A confirmed angle can still be a
    # PASS (we're sitting out) or a SKIP tier; those aren't featured. Because a
    # featured row requires calibrated_prob, n_featured <= n_confirmed <=
    # n_active always.
    featured = sum(1 for r in active if _is_featured(r))
    return {"known": True, "purchasable": bool(active), "n_active": len(active),
            "n_confirmed": confirmed, "n_early": len(active) - confirmed,
            "n_featured": featured,
            "stage": stage, "pending": pending, "invalidated": invalidated}


def _is_confirmed(row: dict) -> bool:
    """Whether a published angle is market-CONFIRMED (firmed) rather than an
    early read — a real line calibrated it (calibrated_prob set, or the
    firmed_at stamp present). Mirrors ``props_core.firm.is_firm`` over a
    stored row."""
    return row.get("calibrated_prob") is not None or bool(row.get("firmed_at"))


def _is_featured(row: dict) -> bool:
    """Whether a published angle is a FEATURED pick — a real, priced call we
    stand behind, i.e. exactly what the site shows as a card. Priced
    (calibrated_prob set), not a pass, not a skip tier. (Invalidation is already
    excluded by the caller, which only counts active rows.)"""
    return (row.get("calibrated_prob") is not None
            and str(row.get("grade") or "") != "pass"
            and str(row.get("pickem_tier") or "") != "skip")


def _row_pending(row: dict) -> list:
    import json
    raw = row.get("pending_json")
    try:
        return json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []


def _has_results(memory, game_pk) -> bool:
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None or game_pk is None:
        return False
    try:
        return bool(repo.results_for_game(game_pk))
    except Exception:  # noqa: BLE001
        return False


def _recent_results(memory, limit: int = 150, sport: str = "mlb") -> list[dict]:
    """The rolling receipts block: the most recently settled published angles,
    graded for accuracy (projected vs actual + the plain-language note). Free
    tier by design — the receipts ARE the trust mechanism."""
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None:
        return []
    try:
        return [result_view(r)
                for r in repo.recent_results(limit=limit, sport=sport)]
    except Exception:  # noqa: BLE001 — an empty block beats a broken feed
        return []


def _published_angles(memory, date_ct: str, sport: str = "mlb") -> list[dict]:
    repo = getattr(memory, "output_feed", None) if memory else None
    if repo is None:
        return []
    try:
        return [angle_view(r) for r in repo.angles_for_date(date_ct, sport)]
    except Exception:  # noqa: BLE001 — an empty block beats a broken feed
        return []


def _track_record(memory, sport: str = "mlb", epoch=None) -> dict:
    """The per-bet-type track record since inception (§ trust hook): win-rates,
    realized ROI, calibration, and the gate's honest suppression counts. Reads
    the sport's OWN graded ledger (``memory.{sport}_thesis``). When ``epoch`` is
    set (the sport declared a current model epoch), every settled read is scoped
    to it — so the site shows THIS model's record, not a predecessor's."""
    empty = {"winrates": [], "roi": [], "calibration": [],
             "projection_accuracy": [], "clv": [], "by_confidence": [],
             "by_grade": [], "by_pickem_tier": [],
             "minutes_accuracy": {"n": 0, "mae": None, "bias": None},
             "attribution": None,
             "suppressed": {"total": 0, "by_reason": {}}}
    repo = getattr(memory, f"{sport}_thesis", None) if memory else None
    if repo is None:
        return empty
    out = {}
    for key, fn in (("winrates", repo.type_winrates),
                    ("roi", repo.type_roi),
                    ("calibration", repo.type_calibration),
                    ("projection_accuracy", repo.type_projection_accuracy),
                    ("clv", repo.type_clv),
                    ("by_confidence", repo.confidence_hit_rates),
                    # Conviction segmentation so a recap can LEAD with prime /
                    # top-pick performance instead of a flat all-angles number.
                    ("by_grade", repo.grade_hit_rates),
                    ("by_pickem_tier", repo.pickem_hit_rates)):
        try:
            out[key] = fn(epoch=epoch)
        except Exception:  # noqa: BLE001
            out[key] = []
    out["minutes_accuracy"] = _minutes_accuracy(memory, sport)
    out["attribution"] = _attribution(memory, sport)
    try:
        out["suppressed"] = repo.rejection_counts()
    except Exception:  # noqa: BLE001
        out["suppressed"] = {"total": 0, "by_reason": {}}
    return out


def _minutes_accuracy(memory, sport: str) -> dict:
    """The model's own minutes self-grade ({mae, bias, n}) — the honest
    methodology stat a trust panel surfaces. Absent → zeros."""
    default = {"n": 0, "mae": None, "bias": None}
    try:
        rep = memory.system.get_system_state(f"{sport}_minutes_accuracy")
    except Exception:  # noqa: BLE001
        return default
    if not isinstance(rep, dict):
        return default
    return {"n": int(rep.get("n") or 0), "mae": rep.get("mae"),
            "bias": rep.get("bias")}


def _attribution(memory, sport: str) -> dict | None:
    """What the model has LEARNED about its own reasons — the customer-facing
    slice of the sport's attribution report: each evidence factor's honest
    settled record ({key, label, n, predicted, realized, gap, verdict?}) plus
    the miss autopsy. The internal knobs the report also carries (dampeners,
    the learning bookkeeping) never reach the feed — the site shows the
    scorecard, not the engine room. None until the sport has a settled
    sample."""
    try:
        rep = memory.system.get_system_state(f"{sport}_attribution")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(rep, dict) or not int(rep.get("settled") or 0):
        return None
    return {"as_of": rep.get("as_of"),
            "factors": list(rep.get("factors") or []),
            "misses": rep.get("misses")
            or {"n": 0, "projection_misses": 0, "line_misses": 0,
                "near_misses": 0, "blowout_misses": 0}}


def _predictability(memory, sport: str = "mlb") -> list[dict]:
    """The bet-type predictability ranking (structural priors, empirically
    tilted once types have a settled record) — what the product leads with.
    The structural priors are per-sport; a sport that hasn't registered its
    profile yet gets an empty ranking rather than another sport's types."""
    try:
        from bet_priority import rank_bet_types, score_bet_types
        if sport != "mlb":
            # Per-sport structural priors land with each sport's niche
            # (basketball's arrive in its labels/priors module). Until then the
            # honest ranking for an unknown sport is empty, never MLB's.
            return []
        repo = getattr(memory, f"{sport}_thesis", None) if memory else None
        if repo is None:
            return rank_bet_types()
        return rank_bet_types(score_bet_types(
            roi_rows=repo.type_roi(), calibration_rows=repo.type_calibration()))
    except Exception:  # noqa: BLE001
        return []
