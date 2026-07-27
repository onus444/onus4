"""A readiness snapshot of the attribution loop — how much has the model
learned about its own reasons, and is a sport ready to flip the feedback dial?

Run from the Railway shell (or any box with the memory DB):

    python scripts/attribution_status.py                # both sports
    python scripts/attribution_status.py --sport wnba
    python scripts/attribution_status.py --db /path/to/onus4_memory.sqlite

It reads the settled record live (not the stale nightly snapshot), and for
each model factor prints how many settled calls it has fired on toward the
60-call verdict threshold, its current verdict, and its hit rate vs the model's
own forecast — then a bottom-line FLIP / NOT YET call per sport.

The flip rule it checks (the same one the code enforces):
  1. a factor only earns a verdict past 60 settled fired calls, AND
  2. the unreliable/earning sign holds on both halves of the sample.
This probe shows (1) and (2) as of NOW. The remaining human check — that a
factor's verdict has stayed STABLE across ~2-3 weekly autopsies, not flipped
around — only you can confirm by watching the weekly Discord self-audit; a
single green snapshot here is necessary, not sufficient. Read-only; no engine
state is touched.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from props_core.attribution import (MIN_VERDICT_SAMPLE,  # noqa: E402
                                    attribution_report)


def _epoch_for(sport: str):
    if sport == "wnba":
        from niches.basketball.epoch import MODEL_EPOCH
        return MODEL_EPOCH
    if sport == "epl":
        from niches.soccer.epoch import MODEL_EPOCH
        return MODEL_EPOCH
    return None                                    # mlb has no epoch layer


def _report_for(mem, sport: str) -> dict:
    """The fresh report over the sport's settled-with-evidence sample."""
    epoch = _epoch_for(sport)
    rows = mem.output_feed.settled_with_evidence(sport, epoch=epoch, limit=2000)
    rep = attribution_report(rows)
    rep["epoch"] = epoch
    return rep


def _print_sport(mem, sport: str) -> None:
    rep = _report_for(mem, sport)
    ep = f" · model epoch {rep['epoch']}" if rep.get("epoch") else ""
    print(f"\n=== {sport.upper()} ==={ep}")
    print(f"settled angles graded: {rep['settled']}")

    factors = rep["factors"]
    if not factors:
        print("  no factor has fired on a settled angle yet — nothing to grade.")
    else:
        print(f"  factor{'':16} fired   toward-60   verdict      "
              "realized vs forecast")
        for f in factors:
            n = f["n"]
            bar = min(n, MIN_VERDICT_SAMPLE)
            toward = f"{bar}/{MIN_VERDICT_SAMPLE}" + ("+" if n > MIN_VERDICT_SAMPLE
                                                      else "")
            verdict = f.get("verdict") or "(small sample)"
            print(f"  {f['label']:20} {n:5}   {toward:>9}   {verdict:12} "
                  f"{_pct(f['realized'])} vs {_pct(f['predicted'])} "
                  f"({_signed(f['gap'])})")

    m = rep["misses"]
    if m.get("n"):
        print(f"  misses: {m['n']} total — {m['projection_misses']} projection / "
              f"{m['line_misses']} line · {m['near_misses']} near / "
              f"{m['blowout_misses']} blowout")

    _print_identity(mem, sport)
    _print_rate_coverage(mem, sport)
    _print_layers(mem, sport)

    # The bottom line: what WOULD the dial do today, and is it safe?
    damp = rep["dampeners"]
    ready = [f for f in factors
             if f.get("verdict") in ("earning", "unreliable")]
    print("  ---")
    if not ready:
        print("  READINESS: NOT YET — no factor has an earned verdict on a "
              "real sample. Flipping the dial today would change nothing "
              "(and risks acting on noise). Keep watching the weekly autopsy.")
    else:
        cuts = ", ".join(f"{k} ×{v}" for k, v in sorted(damp.items())) or "none"
        print(f"  READINESS: {len(ready)} factor(s) have earned a verdict "
              f"(trust cuts the dial would apply: {cuts}).")
        print("  → SAFE TO FLIP once these verdicts have held STABLE across "
              "2-3 weekly autopsies. A single snapshot isn't proof.")


def _print_identity(mem, sport: str) -> None:
    """The identity block: what share of the league we can actually name.

    This is a precondition, not a nice-to-have — an unresolved player is never
    published, so a falling join rate shows up as a quietly shrinking board.
    Reported so it can never be quiet."""
    try:
        cov = mem.system.get_system_state(f"{sport}_identity") or {}
    except Exception:  # noqa: BLE001
        return
    if not cov.get("n_fpl"):
        return
    rate = cov.get("rate")
    print(f"  identity: {cov.get('resolved')}/{cov.get('n_fpl')} players "
          f"confirmed against the ESPN roster "
          f"({_pct(rate)}) · {cov.get('unresolved')} unresolved")
    by_rule = cov.get("by_rule") or {}
    if by_rule:
        print("    matched by: "
              + ", ".join(f"{k} ×{v}" for k, v in sorted(by_rule.items())))
    if rate is not None and rate < 0.90:
        print("    ⚠ below 90% — every unresolved player is silently "
              "unpublishable. Check the name aliases before blaming the model.")


def _print_rate_coverage(mem, sport: str) -> None:
    """What share of players we have a REAL per-90 for, per stat.

    A prop that abstains leaves no trace on the board, so without this a
    half-empty slate and a quiet matchday look the same. 0% is not a bug — it
    is the honest statement that we have no player-level data for that stat
    and are declining to publish a positional average instead."""
    try:
        cov = mem.system.get_system_state(f"{sport}_rate_coverage") or {}
    except Exception:  # noqa: BLE001
        return
    if not cov:
        return
    print("  rate coverage (players priced off their OWN record vs the "
          "positional average):")
    for stat, entry in sorted(cov.items()):
        real, blind = entry.get("real") or 0, entry.get("baseline_only") or 0
        note = "  ← BLIND: this prop abstains entirely" if not real else ""
        print(f"    {stat:18} {_pct(entry.get('rate')):>4}  "
              f"({real} real / {real + blind} players){note}")


def _print_layers(mem, sport: str) -> None:
    """The data-audit block: each layer's with/without record and verdict,
    computed fresh over the same settled sample (the raw-materials view)."""
    from props_core.data_audit import layer_report
    rows = mem.output_feed.settled_with_evidence(sport, epoch=_epoch_for(sport),
                                                 limit=2000)
    layers = layer_report(rows)
    if not layers:
        print("  data audit: no layer stamps in the settled sample yet "
              "(stamping began with the data-ledger deploy).")
        return
    print("  data audit (hit rate WITH layer vs WITHOUT, within market type):")
    for e in layers:
        verdict = e.get("verdict") or "(no comparison yet)"
        delta = f"{e['delta'] * 100:+.0f}pts" if e.get("delta") is not None \
            else "   n/a"
        print(f"    {e['layer']:18} with {_pct(e['present_hit']):>4} "
              f"(n={e['present_n']:<4}) vs without {_pct(e['absent_hit']):>4} "
              f"(n={e['absent_n']:<4})  {delta:>7}  {verdict}")
        gap = ((e.get("miss_missing_rate") or 0)
               - (e.get("hit_missing_rate") or 0))
        if gap >= 0.10:
            print(f"    {'':18} ↳ wishlist: missing on "
                  f"{_pct(e['miss_missing_rate'])} of misses vs "
                  f"{_pct(e['hit_missing_rate'])} of hits")


def _pct(v) -> str:
    return "  ?" if v is None else f"{v * 100:.0f}%"


def _signed(v) -> str:
    return "?" if v is None else f"{v * 100:+.0f}pts"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("ONUS4_MEMORY",
                                                   "onus4_memory.sqlite"))
    ap.add_argument("--sport", choices=["mlb", "wnba", "epl"], default=None,
                    help="one sport; default prints both")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print(f"FAIL: memory DB not found at {args.db} "
              "(pass --db or set ONUS4_MEMORY)")
        return 1

    from store.market_memory import MarketMemory
    mem = MarketMemory(args.db)
    try:
        print(f"attribution readiness — reading {args.db}")
        print("verdict needs 60+ fired calls AND a stable sign on both halves; "
              "this shows where each factor stands now.")
        for sport in ([args.sport] if args.sport else ["mlb", "wnba", "epl"]):
            try:
                _print_sport(mem, sport)
            except Exception as exc:  # noqa: BLE001 — one sport never blocks
                print(f"\n=== {sport.upper()} ===\n  read failed: {exc}")
    finally:
        mem.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
