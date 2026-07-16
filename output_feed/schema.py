"""The versioned shape of a published angle — output_feed contract v1.

Single responsibility: turn an internal angle card (the thesis generator's
dict) into the frozen, versioned row/record the publication contract promises.
Pure functions, no I/O; the publisher persists what this shapes and the reader
re-exposes it. Bump ``FEED_VERSION`` on any breaking field change so a consumer
can pin.
"""

from __future__ import annotations

import json

from output_feed.evidence import feed_evidence
from props_core.drivers import derive_drivers
from props_core.firm import is_firm

FEED_VERSION = 1

# The legal framing that must ride adjacent to every published angle, baked
# into the contract itself so no consumer surface can forget it.
DISCLAIMER = (
    "Parlay Bay presents data-driven suggestions and historical statistical "
    "analysis for entertainment. It does not give betting advice, does not "
    "guarantee outcomes, and does not place bets on anyone's behalf.")

# Confidence tier cutpoints (on the model's 0-1 confidence). Coarser than the
# raw percentage on purpose: the public product speaks in tiers, the raw number
# stays available beside it.
_CONF_HIGH = 0.70
_CONF_MEDIUM = 0.45


def confidence_tier(confidence) -> str | None:
    """``high`` / ``medium`` / ``low`` from a 0-1 confidence, None when the
    angle carries no confidence at all."""
    try:
        c = float(confidence)
    except (TypeError, ValueError):
        return None
    if c >= _CONF_HIGH:
        return "high"
    if c >= _CONF_MEDIUM:
        return "medium"
    return "low"


def angle_row(card: dict, game: dict | None = None, *,
              thesis_ledger_id: int | None = None,
              date_ct: str | None = None,
              published_at: str | None = None,
              stage: str = "final",
              pending: list | None = None,
              caveat: str | None = None,
              sport: str = "mlb") -> dict:
    """The durable v1 row for one gate-passed angle card (the shape
    ``OutputFeedRepo.append`` persists). ``game`` is the slate game dict the
    angle belongs to (teams + first pitch); identity fields degrade to None
    rather than raising — the repo refuses rows missing the hard requireds.

    ``stage`` is ``final`` (the confirmed-cast call) or ``preliminary`` (a
    lineup-independent call published early, honestly marked); ``pending`` lists
    what a preliminary angle is still waiting on and ``caveat`` is its banner.
    Both are empty/None for a final angle — the v1 shape is unchanged for it."""
    game = game or {}
    reasons = [str(r) for r in (card.get("reasons") or []) if r]
    pend = [str(p) for p in (pending or []) if p]
    return {
        "feed_version": FEED_VERSION,
        # Which sport's engine published this row — the multi-sport seam the
        # consumer filters on (?sport=). Every pre-existing row is 'mlb'.
        "sport": str(sport or "mlb"),
        "game_pk": card.get("game_pk"),
        "date_ct": date_ct,
        "home_team": game.get("home_team"),
        "away_team": game.get("away_team"),
        "first_pitch": game.get("game_datetime"),
        "player": card.get("player"),
        "player_id": card.get("player_id"),
        "player_team": card.get("player_team"),
        "market_type": card.get("market_type"),
        "bet_type_label": card.get("label") or _label(card.get("market_type")),
        "side": card.get("side"),
        "line": card.get("line"),
        "threshold_mode": card.get("threshold_mode"),
        "line_label": card.get("line_label"),
        "headline": card.get("headline"),
        "model_prob": card.get("model_prob"),
        "confidence": card.get("confidence"),
        "confidence_tier": confidence_tier(card.get("confidence")),
        "strength": card.get("strength"),
        # +EV / -EV / fair vs the market line (None when unpriced) — lets the paid
        # reveal explain a model-strong lean the market fades (strength='lean').
        "market_verdict": card.get("market_verdict"),
        "predictability_tier": card.get("predictability_tier"),
        "predictability_score": card.get("predictability_score"),
        # Honest odds (v1-additive; None when unpriced): the shop-window verdict
        # (prime/solid/pass), the market-shrunk side win probability, fair/book
        # American prices, EV at the offered price, and the one-line plain-
        # English call. The consumer shows THESE, not the raw model number.
        "grade": card.get("grade"),
        "calibrated_prob": card.get("calibrated_prob"),
        "fair_american": card.get("fair_american"),
        "book_american": card.get("book_american"),
        "ev_pct_offered": card.get("ev_pct_offered"),
        "simple_call": card.get("simple_call"),
        # The pick'em lens (fixed-multiplier apps): the leg's tier by how likely
        # our side is to hit, and the plain 'X% to hit' call. The site's default
        # (Chalkboard-style) view ranks by these; the sportsbook view ranks by
        # the odds fields above. Both read the SAME calibrated_prob.
        "pickem_tier": card.get("pickem_tier"),
        "pickem_call": card.get("pickem_call"),
        # Trust signals (v1-additive): the market's event probability at this
        # publish (what line_move is measured from at maturation) and the
        # player's own recent hit-rate vs this line ('cleared in 7 of last
        # 10'). line_move itself is repo-computed at maturation.
        "market_prob": card.get("market_prob"),
        "recent_hit_rate": card.get("recent_hit_rate"),
        "reasons_json": json.dumps(reasons) if reasons else None,
        "thesis_ledger_id": thesis_ledger_id,
        "validation_gated": 1,
        "published_at": published_at,
        "stage": stage,
        "pending_json": json.dumps(pend) if pend else None,
        "caveat": caveat,
        # Epoch-2 site surfaces (v1-additive): the curated typed factor object
        # (the site's expand view + the derived 'why' chips both read this), the
        # model epoch that produced the row, and when it first firmed (a real
        # price calibrated it — a freshness stamp; None while an early read).
        "evidence_json": _evidence_json(card),
        "model_epoch": card.get("model_epoch"),
        "firmed_at": published_at if is_firm(card) else None,
    }


def result_row(receipt: dict, *, angle_id: int,
               thesis_ledger_id: int | None = None,
               settled_at: str | None = None,
               published_at: str | None = None,
               sport: str = "mlb") -> dict:
    """The durable v1 receipt row for one settled published angle (the shape
    ``OutputFeedRepo.append_result`` persists). ``receipt`` is the niche's
    accuracy receipt (projected vs actual, projection_error, cleared_by, note);
    this only maps it onto the contract columns and stamps identity."""
    receipt = receipt or {}
    return {
        "sport": str(sport or "mlb"),
        "angle_id": int(angle_id),
        "thesis_ledger_id": thesis_ledger_id,
        "game_pk": receipt.get("game_pk"),
        "date_ct": receipt.get("date_ct"),
        "player": receipt.get("player"),
        "market_type": receipt.get("market_type"),
        "side": receipt.get("side"),
        "line": receipt.get("line"),
        "line_label": receipt.get("line_label"),
        "projected": receipt.get("projected"),
        "projected_stat": receipt.get("projected_stat"),
        "actual": receipt.get("actual"),
        "call_hit": _int_bool(receipt.get("call_hit")),
        "event_hit": _int_bool(receipt.get("event_hit")),
        "projection_error": receipt.get("projection_error"),
        "cleared_by": receipt.get("cleared_by"),
        "note": receipt.get("note"),
        "model_prob": receipt.get("model_prob"),
        "confidence": receipt.get("confidence"),
        "settled_at": settled_at,
        "published_at": published_at,
        # Conviction + epoch carried from the settled angle so recaps can
        # segment performance by grade / pick'em tier and scope to an epoch.
        "grade": receipt.get("grade"),
        "pickem_tier": receipt.get("pickem_tier"),
        "model_epoch": receipt.get("model_epoch"),
    }


def result_view(row: dict) -> dict:
    """A stored receipt row as the consumer-facing record: SQLite ints back to
    booleans, nothing else transformed — receipts are already plain."""
    out = dict(row)
    for key in ("call_hit", "event_hit"):
        if out.get(key) is not None:
            out[key] = bool(out[key])
    return out


def _int_bool(v) -> int | None:
    if v is None:
        return None
    return 1 if v else 0


def angle_view(row: dict) -> dict:
    """A stored row as the consumer-facing record: ``reasons`` + ``pending`` back
    to lists, ``validation_gated`` / ``invalidated`` to bools, internal linkage
    kept (a consumer may key settled outcomes off ``thesis_ledger_id``).

    ``stage`` tells the consumer whether to render the angle as a preliminary
    (early, may refine) or final call; ``invalidated`` (+ reason) says the call
    is dead — render it struck-through with the reason, honestly, for a buyer who
    already unlocked it. Old v1 rows have ``stage='final'`` and ``invalidated``
    false, so their view is byte-for-byte what v1 always returned."""
    out = dict(row)
    raw = out.pop("reasons_json", None)
    try:
        out["reasons"] = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        out["reasons"] = []
    pend = out.pop("pending_json", None)
    try:
        out["pending"] = json.loads(pend) if pend else []
    except (TypeError, ValueError):
        out["pending"] = []
    out["validation_gated"] = bool(out.get("validation_gated"))
    out["stage"] = out.get("stage") or "final"
    out["invalidated"] = bool(out.get("invalidated"))
    # Epoch-2 surfaces: the stored curated factor object → ``evidence`` (typed,
    # documented) and the ordered material ``drivers`` derived from it. Old v1
    # rows have no evidence_json → both empty, byte-compatible with v1.
    ejson = out.pop("evidence_json", None)
    try:
        evidence = json.loads(ejson) if ejson else {}
    except (TypeError, ValueError):
        evidence = {}
    out["evidence"] = evidence
    out["drivers"] = derive_drivers(evidence, out.get("side"))
    return out


def _evidence_json(card: dict) -> str | None:
    """The curated typed factor object as stored JSON (None when the card
    carries no documented factors — an unpriced early read still stores its
    factors; a bare legacy card stores nothing)."""
    ev = feed_evidence(card)
    return json.dumps(ev) if ev else None


def _label(market_type) -> str | None:
    """The human bet-type label, from the niche's single source of truth."""
    try:
        from niches.mlb.labels import bet_type_label
        return bet_type_label(market_type)
    except Exception:  # noqa: BLE001 — a label must never block publication
        return None
