"""Shrink the model's probability toward the sharp market — the honest edge.

Single responsibility: decide how much of OUR number survives contact with the
de-vigged sportsbook consensus, per (bet type, side), and produce the calibrated
probability every downstream judgment (edge, EV, Kelly, the "+EV" badge, the
displayed win %) should use.

Why this exists: ranking angles by ``model − market`` systematically surfaces the
picks where the model most OVERSHOT the sharp line (the optimizer's curse) — the
exact leak the strikeout-over track record shows (rated 64%, realized ~56%,
negative ROI, sold as "+EV"). A de-vigged multi-book consensus is a strong prior;
the honest read of "we say 64, the market says 55" is usually "we overshot", not
"free edge". So the model's probability is pulled toward the market, and how far
it is trusted is EARNED per (type, side) from its own settled record: realized
ROI (the money truth) and closing-line value (did our calls beat the close —
sharpness independent of variance). A side that has made money and beaten the
close keeps more of its own number; an unproven or money-losing side defers to
the market. Pure math over plain dicts — no I/O, no SQL, no fetching.
"""

from __future__ import annotations

# Model weight for a side with NO settled track record: market-heavy, because a
# de-vigged consensus across books is sharp and our unproven number is not.
_W_UNPROVEN = 0.30
# The trust a side can EARN (or lose): even a stellar record keeps some market
# anchor; even a proven-bad side keeps a sliver so it can re-learn.
_W_MIN, _W_MAX = 0.10, 0.65
# Sample shrinkage: ~this many settled priced bets move trust halfway from the
# unproven prior to the record-earned target (mirrors bet_priority's philosophy).
_SHRINK_K = 40.0

# Performance mapping: ROI carries most of the verdict (money is the truth),
# CLV the rest (sharpness signal, independent of one game's variance).
_ROI_WEIGHT, _CLV_WEIGHT = 0.65, 0.35
# ±0.5 ROI/unit maps the ROI score to [0, 1]; ±5% average CLV maps CLV likewise.
_ROI_SPAN, _CLV_SPAN = 0.5, 0.05


def trust_weight(track: dict | None) -> float:
    """How much of the MODEL's probability to keep for one (type, side), in
    [_W_MIN, _W_MAX]. ``track`` is that side's settled record:
    ``{roi, bets, avg_clv, clv_bets}`` (any field may be missing) — from
    ``MLBThesisRepo.type_roi()`` / ``side_clv()``. No record → the unproven
    prior. The earned target blends ROI and CLV scores, then sample-size
    shrinkage pulls from the prior toward that target, so one hot week never
    buys full self-trust and one cold week never zeroes it."""
    if not track:
        return _W_UNPROVEN
    parts: list[tuple[float, float, int]] = []      # (weight, score01, n)
    roi, bets = track.get("roi"), int(track.get("bets") or 0)
    if roi is not None and bets > 0:
        score = 0.5 + float(roi) / (2.0 * _ROI_SPAN)
        parts.append((_ROI_WEIGHT, max(0.0, min(1.0, score)), bets))
    clv, clv_bets = track.get("avg_clv"), int(track.get("clv_bets") or 0)
    if clv is not None and clv_bets > 0:
        score = 0.5 + float(clv) / (2.0 * _CLV_SPAN)
        parts.append((_CLV_WEIGHT, max(0.0, min(1.0, score)), clv_bets))
    if not parts:
        return _W_UNPROVEN
    total_w = sum(w for w, _, _ in parts)
    perf = sum(w * s for w, s, _ in parts) / total_w      # 0 bad … 1 good
    # A NEUTRAL record (perf 0.5) earns exactly the unproven prior; a losing
    # record maps below it toward _W_MIN, a winning one above toward _W_MAX —
    # so mild losses always cost trust, never accidentally buy it.
    if perf >= 0.5:
        target = _W_UNPROVEN + (perf - 0.5) * 2.0 * (_W_MAX - _W_UNPROVEN)
    else:
        target = _W_MIN + perf * 2.0 * (_W_UNPROVEN - _W_MIN)
    n = max(n for _, _, n in parts)
    blend = n / (n + _SHRINK_K)
    w = _W_UNPROVEN + blend * (target - _W_UNPROVEN)
    return round(max(_W_MIN, min(_W_MAX, w)), 4)


def shrink(model_prob: float, market_prob: float, weight: float) -> float:
    """The calibrated probability: the convex blend of our number and the
    market's, at the trust the side has earned."""
    w = max(0.0, min(1.0, float(weight)))
    return round(w * float(model_prob) + (1.0 - w) * float(market_prob), 4)


def side_track(roi_rows: list | None, clv_rows: list | None) -> dict:
    """``{(market_type, side): {roi, bets, avg_clv, clv_bets}}`` — one lookup
    table per scan, assembled from the thesis repo's aggregates so pricing never
    touches SQL. Missing metrics simply stay absent (trust_weight degrades)."""
    track: dict[tuple, dict] = {}
    for r in roi_rows or []:
        mt, side = r.get("market_type"), str(r.get("side") or "").upper()
        if not mt or not side:
            continue
        rec = track.setdefault((mt, side), {})
        rec["roi"] = r.get("roi")
        rec["bets"] = int(r.get("bets") or 0)
    for r in clv_rows or []:
        mt, side = r.get("market_type"), str(r.get("side") or "").upper()
        if not mt or not side:
            continue
        rec = track.setdefault((mt, side), {})
        rec["avg_clv"] = r.get("avg_clv")
        rec["clv_bets"] = int(r.get("bets") or 0)
    return track
