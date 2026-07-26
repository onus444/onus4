"""Attribution — grade each model INGREDIENT on its own settled record.

Single responsibility: turn settled angle rows (each joined to the evidence
factors that built it) into (a) a per-factor reliability report — "when the
usage-bump reason fired, did our calls win more or less than we predicted?" —
(b) a miss taxonomy that names WHY the misses missed, and (c) the small,
bounded dampeners a proven-unreliable factor earns. The calibration shift
(``calibration_shift``) corrects HOW CONFIDENT the system is; this corrects
WHICH REASONS it trusts — the next-order term, learned with the same
discipline: sample floors, train/holdout agreement, hard clamps, one factor
at a time (marginal, never combinations — combinations divide the sample
into noise).

Everything is call-space: ``predicted`` is the probability we gave OUR OWN
call (a NO call at model_prob .40 predicts itself at .60), ``realized`` is the
call's actual hit rate — so the report reads exactly like a customer scorecard.

Pure functions over plain rows. No I/O, no SQL, no sport knowledge: the
factors graded are the documented public evidence shape
(``output_feed.evidence.EVIDENCE_FIELDS``), so any sport that stamps evidence
is graded by this module unchanged.
"""

from __future__ import annotations

# ---------------------------------------------------------------- gradable set
# The factors worth grading: real levers on the projection, each with a
# customer-appropriate label (this text can reach the site) and the deviation
# that counts as "fired" — matched to the thresholds ``props_core.drivers``
# already uses for the why-chips, so a chip and its track record agree.
# kind: "multiplier" (neutral 1.0) or "signed" (neutral 0.0, e.g. steam).
_MULT_FIRED = 0.02          # a multiplier 2% off neutral materially moved a call
_SIGNED_FIRED = 0.03        # a signed factor (steam) past the steam-gate size

FACTOR_SPECS: tuple = (
    # Basketball factors.
    ("opponent_factor", "Matchup edge", "multiplier"),
    ("usage_factor", "Usage bump", "multiplier"),
    ("returning_factor", "Teammate back", "multiplier"),
    ("blowout_minutes_factor", "Blowout risk", "multiplier"),
    ("pace_factor", "Pace", "multiplier"),
    ("rest_factor", "Schedule spot", "multiplier"),
    ("venue_factor", "Home/away split", "multiplier"),
    # Baseball factors (public aliases stamped by the MLB niche's
    # public_factors module).
    ("opposing_pitcher_factor", "Opposing pitcher", "multiplier"),
    ("platoon_factor", "Platoon split", "multiplier"),
    ("park_factor", "Park", "multiplier"),
    ("statcast_factor", "Statcast form", "multiplier"),
    ("pitch_mix_factor", "Pitch mix", "multiplier"),
    ("umpire_factor", "Umpire", "multiplier"),
    ("opponent_lineup_factor", "Opposing lineup", "multiplier"),
    # Soccer factors (stamped by the soccer thesis).
    ("game_script_factor", "Game script", "multiplier"),
    # Shared.
    ("steam_move", "Market steam", "signed"),
)

# ------------------------------------------------------------------ discipline
# No verdict below this many FIRED settled rows — report-only until then.
MIN_VERDICT_SAMPLE = 60
# A verdict needs the gap to be at least this big AND to hold the same sign on
# both the train and holdout halves; otherwise the factor is "neutral".
_MIN_GAP = 0.03
# The dampener a proven-unreliable factor earns: it keeps its direction but
# claims proportionally less, floored — a factor can be trusted LESS, never
# flipped or silenced.
_DAMP_SLOPE = 2.5
DAMP_FLOOR = 0.5

# Miss taxonomy distances (stat units off the settling line).
_NEAR_MISS = 1.0
_BLOWOUT_MISS = 3.0


# ------------------------------------------------------------ the factor report

def factor_report(rows: list[dict], *,
                  min_verdict_sample: int = MIN_VERDICT_SAMPLE) -> list[dict]:
    """One entry per gradable factor that ever fired:
    ``{key, label, n, predicted, realized, gap, verdict?}`` — ``gap`` is
    realized − predicted call hit rate over the rows where the factor fired.
    ``verdict`` ('earning' / 'neutral' / 'unreliable') appears only past the
    sample floor and only when the gap's sign survives the train/holdout
    split; below the floor the honest numbers stand alone."""
    out: list[dict] = []
    for key, label, kind in FACTOR_SPECS:
        fired = [(p, hit) for p, hit, ev in _call_rows(rows)
                 if _fired(ev.get(key), kind)]
        if not fired:
            continue
        n = len(fired)
        predicted = sum(p for p, _ in fired) / n
        realized = sum(h for _, h in fired) / n
        entry = {"key": key, "label": label, "n": n,
                 "predicted": round(predicted, 4),
                 "realized": round(realized, 4),
                 "gap": round(realized - predicted, 4)}
        verdict = _verdict(fired, min_verdict_sample)
        if verdict is not None:
            entry["verdict"] = verdict
        out.append(entry)
    out.sort(key=lambda e: -e["n"])
    return out


def _verdict(fired: list[tuple], min_sample: int) -> str | None:
    """'earning' / 'neutral' / 'unreliable' — or None below the sample floor.
    A non-neutral verdict needs the gap at magnitude on the WHOLE sample and
    the same sign on both halves of a chronological split (the cheap holdout:
    a real factor bias shows up in both halves; noise flips sign)."""
    if len(fired) < int(min_sample):
        return None
    gap = _gap(fired)
    mid = len(fired) // 2
    a, b = _gap(fired[:mid]), _gap(fired[mid:])
    if gap >= _MIN_GAP and a > 0 and b > 0:
        return "earning"
    if gap <= -_MIN_GAP and a < 0 and b < 0:
        return "unreliable"
    return "neutral"


def _gap(pairs: list[tuple]) -> float:
    if not pairs:
        return 0.0
    return (sum(h for _, h in pairs) - sum(p for p, _ in pairs)) / len(pairs)


# ------------------------------------------------------------------- dampeners

def dampeners(report: list[dict]) -> dict[str, float]:
    """``{factor_key: weight}`` for every factor the report judged UNRELIABLE —
    the bounded trust dial the next build applies. Weight shrinks with how far
    the factor over-promised (gap −0.05 → ~0.88) and never drops below the
    floor: dampened, not silenced."""
    out: dict[str, float] = {}
    for e in report:
        if e.get("verdict") != "unreliable":
            continue
        w = 1.0 + float(e["gap"]) * _DAMP_SLOPE
        out[e["key"]] = round(max(DAMP_FLOOR, min(1.0, w)), 3)
    return out


def apply_dampeners(factors: dict | None,
                    damp: dict[str, float] | None) -> dict:
    """The factor dict with each dampened MULTIPLIER pulled toward neutral:
    ``f' = 1 + w·(f − 1)`` — same direction, smaller claim. Signed factors
    scale directly (``v' = w·v``). Unknown keys pass through untouched; the
    result is a new dict (input never mutated)."""
    factors = dict(factors or {})
    if not damp:
        return factors
    kinds = {key: kind for key, _, kind in FACTOR_SPECS}
    for key, w in damp.items():
        v = factors.get(key)
        if v is None or kinds.get(key) is None:
            continue
        try:
            v, w = float(v), float(w)
        except (TypeError, ValueError):
            continue
        w = max(DAMP_FLOOR, min(1.0, w))
        factors[key] = round(1.0 + w * (v - 1.0), 4) \
            if kinds[key] == "multiplier" else round(w * v, 4)
    return factors


# -------------------------------------------------------------- miss taxonomy

def miss_report(rows: list[dict]) -> dict:
    """Name the misses: ``{n, projection_misses, line_misses, near_misses,
    blowout_misses}`` over the settled rows whose call LOST.

    - projection miss: our projected stat sat on the WRONG side of the
      settling line — the point estimate itself misled (a modeling problem).
    - line miss: the projection was on the right side but the call still lost
      — variance / line placement (a different disease, a different cure).
    - near miss (|cleared_by| ≤ 1 stat unit) vs blowout miss (≥ 3): how far
      wrong — a board full of near-misses needs a nudge, not a rebuild.
    Rows missing the fields a split needs are counted in ``n`` only."""
    misses = [r for r in rows if _as_int(r.get("call_hit")) == 0]
    proj = line_ = near = blow = 0
    for r in misses:
        cleared = _num(r.get("cleared_by"))
        if cleared is not None:
            if abs(cleared) <= _NEAR_MISS:
                near += 1
            elif abs(cleared) >= _BLOWOUT_MISS:
                blow += 1
            projected, actual = _num(r.get("projected")), _num(r.get("actual"))
            if projected is not None and actual is not None:
                ref = actual - cleared          # the settling line, recovered
                if (projected >= ref) != (cleared >= 0):
                    proj += 1
                else:
                    line_ += 1
    return {"n": len(misses), "projection_misses": proj, "line_misses": line_,
            "near_misses": near, "blowout_misses": blow}


# ------------------------------------------------------------ the full report

def attribution_report(rows: list[dict], *,
                       min_verdict_sample: int = MIN_VERDICT_SAMPLE) -> dict:
    """The complete attribution read for one sport's settled sample:
    ``{settled: n, factors: [...], misses: {...}, dampeners: {...}}``.
    ``dampeners`` is what the (config-gated) feedback dial would apply — always
    computed so the report shows it, applied only when the dial is on."""
    report = factor_report(rows, min_verdict_sample=min_verdict_sample)
    return {"settled": len(rows), "factors": report,
            "misses": miss_report(rows), "dampeners": dampeners(report)}


# --------------------------------------------------------------------- helpers

def _call_rows(rows: list[dict]):
    """(predicted_call_prob, call_hit, evidence) per usable row — call-space:
    a NO call at model_prob .40 predicted ITSELF at .60."""
    for r in rows or []:
        hit = _as_int(r.get("call_hit"))
        mp = _num(r.get("model_prob"))
        if hit is None or mp is None:
            continue
        p = mp if str(r.get("side") or "").upper() == "YES" else 1.0 - mp
        yield p, hit, (r.get("evidence") or {})


def _fired(value, kind: str) -> bool:
    v = _num(value)
    if v is None:
        return False
    return abs(v - 1.0) >= _MULT_FIRED if kind == "multiplier" \
        else abs(v) >= _SIGNED_FIRED


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _as_int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
