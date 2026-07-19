"""Data audit — grade each DATA LAYER on its measured contribution.

Single responsibility: turn settled angle rows (each stamped with the data
layers that were PRESENT when it was priced — ``evidence.layers_present``,
written by each sport's data ledger) into (a) a per-layer report — "calls made
WITH this layer vs WITHOUT it: hit rates and the delta" — and (b) the
wishlist — "misses were missing this layer at N× the rate hits were". The
calibration shift corrects HOW CONFIDENT the system is, attribution corrects
WHICH REASONS it trusts; this corrects WHICH RAW MATERIALS it trusts — the
third loop, learned with the same discipline.

The #1 threat here is confounding: data is NOT missing at random (Statcast is
missing for obscure players, who also get thin lines). So every delta is
computed WITHIN market type and combined as a stratified (sample-weighted)
mean — never a raw pooled difference — and a verdict additionally needs real
sample in BOTH cells plus sign agreement across a chronological train/holdout
split. A layer that is always present (or always absent) in a market type has
nothing to compare there and contributes nothing — honest counts, no verdict.

Pure functions over plain rows. No I/O, no SQL, no sport knowledge: layer
names are whatever the sports stamp, so a new sport is audited by this module
unchanged.
"""

from __future__ import annotations

# ------------------------------------------------------------------ discipline
# A market type contributes to a layer's delta only when BOTH its cells
# (present / absent) have at least this many settled rows.
_MIN_TYPE_CELL = 8
# No verdict below this many rows in BOTH overall cells — report-only.
MIN_VERDICT_CELL = 40
# load_bearing needs at least this stratified delta, holding sign on both
# halves; inert needs the delta provably NEAR ZERO at a bigger sample.
_MIN_GAP = 0.03
_INERT_GAP = 0.015
_INERT_CELL = 80

LOAD_BEARING = "load_bearing"
NEUTRAL = "neutral"
INERT = "inert"


# ------------------------------------------------------------ the layer report

def layer_report(rows: list[dict], *,
                 min_verdict_cell: int = MIN_VERDICT_CELL) -> list[dict]:
    """One entry per stamped layer: ``{layer, present_n, absent_n,
    present_hit, absent_hit, delta, miss_missing_rate, hit_missing_rate,
    verdict?}``. ``delta`` is the within-market-type stratified difference in
    call hit rate (present − absent); the missing rates are the wishlist
    signal. ``verdict`` (load_bearing / neutral / inert) appears only past the
    dual-cell floor and the holdout sign gate."""
    usable = [r for r in rows or [] if _hit(r) is not None]
    universe = _universe(usable)
    out: list[dict] = []
    for layer in sorted({l for ls in universe.values() for l in ls}):
        # Raw totals over the layer's whole applicable universe — reported even
        # when no market type has both cells (always-present / always-absent
        # layers get honest counts and can never earn a verdict).
        raw = _cells(usable, layer, universe, min_cell=0)
        cells = {mt: c for mt, c in raw.items()
                 if c["pn"] >= _MIN_TYPE_CELL and c["an"] >= _MIN_TYPE_CELL}
        present_n = sum(c["pn"] for c in raw.values())
        absent_n = sum(c["an"] for c in raw.values())
        entry = {"layer": layer, "present_n": present_n, "absent_n": absent_n,
                 "present_hit": _rate(sum(c["ph"] for c in raw.values()),
                                      present_n),
                 "absent_hit": _rate(sum(c["ah"] for c in raw.values()),
                                     absent_n),
                 "delta": _stratified(cells)}
        entry.update(_wishlist_rates(usable, layer, universe))
        verdict = _verdict(usable, layer, universe, entry,
                           min_verdict_cell)
        if verdict is not None:
            entry["verdict"] = verdict
        out.append(entry)
    out.sort(key=lambda e: -(e["present_n"] + e["absent_n"]))
    return out


def data_audit_report(rows: list[dict], *,
                      min_verdict_cell: int = MIN_VERDICT_CELL) -> dict:
    """The complete audit for one sport's settled sample:
    ``{settled, layers: [...]}`` — what the nightly cycle persists."""
    return {"settled": len(rows or []),
            "layers": layer_report(rows, min_verdict_cell=min_verdict_cell)}


# ------------------------------------------------------------------- the dial

def confidence_penalty(layers_present, report_layers: list[dict], *,
                       per_layer: float = 0.03, cap: float = 0.08) -> float:
    """The bounded confidence penalty for building WITHOUT proven
    load-bearing layers — what the (config-gated) data dial subtracts. Only
    layers with an earned ``load_bearing`` verdict count; the total is capped
    so missing data can dent conviction, never zero it. Pure."""
    have = set(layers_present or [])
    missing = sum(1 for e in report_layers or []
                  if e.get("verdict") == LOAD_BEARING
                  and e.get("layer") not in have)
    return round(min(float(cap), missing * float(per_layer)), 4)


# --------------------------------------------------------------------- internals

def _universe(rows: list[dict]) -> dict:
    """{market_type: set(layers ever stamped on that type)} — a layer is only
    'absent' from a row when its market type has ever seen it (otherwise it's
    not applicable, not missing)."""
    uni: dict = {}
    for r in rows:
        uni.setdefault(r.get("market_type"), set()).update(_layers(r))
    return uni


def _cells(rows: list[dict], layer: str, universe: dict,
           min_cell: int = _MIN_TYPE_CELL) -> dict:
    """Per-market-type present/absent cells for one layer, keeping only the
    types where BOTH cells clear ``min_cell`` (a one-sided type has nothing
    honest to compare; ``min_cell=0`` returns the raw counts)."""
    by_type: dict = {}
    for r in rows:
        mt = r.get("market_type")
        if layer not in universe.get(mt, ()):
            continue
        c = by_type.setdefault(mt, {"pn": 0, "ph": 0, "an": 0, "ah": 0})
        if layer in _layers(r):
            c["pn"] += 1
            c["ph"] += _hit(r)
        else:
            c["an"] += 1
            c["ah"] += _hit(r)
    return {mt: c for mt, c in by_type.items()
            if c["pn"] >= min_cell and c["an"] >= min_cell}


def _stratified(cells: dict):
    """The sample-weighted mean of within-type deltas — the confounding
    control: types are never pooled raw. None when no type qualifies."""
    if not cells:
        return None
    num = den = 0.0
    for c in cells.values():
        w = c["pn"] + c["an"]
        num += w * (c["ph"] / c["pn"] - c["ah"] / c["an"])
        den += w
    return round(num / den, 4) if den else None


def _verdict(rows, layer, universe, entry, min_cell) -> str | None:
    """load_bearing / neutral / inert past the floors, else None. Sign must
    agree on both chronological halves (noise flips; a real contribution
    doesn't)."""
    delta = entry["delta"]
    if (delta is None or entry["present_n"] < min_cell
            or entry["absent_n"] < min_cell):
        return None
    mid = len(rows) // 2
    a = _stratified(_cells(rows[:mid], layer, universe))
    b = _stratified(_cells(rows[mid:], layer, universe))
    if a is None or b is None:
        return NEUTRAL
    if delta >= _MIN_GAP and a > 0 and b > 0:
        return LOAD_BEARING
    if (abs(delta) <= _INERT_GAP and abs(a) <= 2 * _INERT_GAP
            and abs(b) <= 2 * _INERT_GAP
            and entry["present_n"] >= _INERT_CELL
            and entry["absent_n"] >= _INERT_CELL):
        return INERT
    return NEUTRAL


def _wishlist_rates(rows, layer, universe) -> dict:
    """How often the layer was MISSING among misses vs among hits — the
    'what we didn't know' signal. Computed over rows whose market type has
    the layer in its universe."""
    mm = mn = hm = hn = 0
    for r in rows:
        if layer not in universe.get(r.get("market_type"), ()):
            continue
        missing = layer not in _layers(r)
        if _hit(r):
            hn += 1
            hm += missing
        else:
            mn += 1
            mm += missing
    return {"miss_missing_rate": _rate(mm, mn),
            "hit_missing_rate": _rate(hm, hn)}


def _layers(row: dict) -> set:
    ev = row.get("evidence") or {}
    ls = ev.get("layers_present")
    return set(ls) if isinstance(ls, (list, tuple, set)) else set()


def _hit(row: dict):
    v = row.get("call_hit")
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _rate(num: int, den: int):
    return round(num / den, 4) if den else None
