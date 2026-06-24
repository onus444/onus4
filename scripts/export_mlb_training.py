"""Export settled MLB angles as a training-ready CSV.

Reads the angle ledger's settled rows — each carrying the complete feature vector
the system priced from (``features_json``) plus its real outcome — flattens them
to a rectangular table, and writes a CSV. One settled angle per row:
``[outcome, actual_value, identity...] + [every signal from every data source]``.
That's a complete inputs→outcome dataset for retraining.

Read-only; it only reads the memory DB and writes the CSV you name.

Usage:
    python scripts/export_mlb_training.py [--db PATH] [--out PATH]
                                          [--market-type player_total_bases]
                                          [--limit 5000]
Defaults: --db from $ONUS4_MEMORY (or onus4_memory.sqlite), --out mlb_training.csv
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("ONUS4_MEMORY",
                                                    "onus4_memory.sqlite"))
    ap.add_argument("--out", default="mlb_training.csv")
    ap.add_argument("--market-type", default=None,
                    help="restrict to one prop type (e.g. player_total_bases)")
    ap.add_argument("--limit", type=int, default=5000)
    args = ap.parse_args()

    if not os.path.exists(args.db):
        print(f"FAIL: memory DB not found at {args.db} "
              "(pass --db or set ONUS4_MEMORY)")
        sys.exit(1)

    from niches.mlb.training_export import to_csv, training_records
    from store.market_memory import MarketMemory

    mem = MarketMemory(args.db)
    try:
        rows = mem.mlb_thesis.settled_training_rows(limit=args.limit)
    finally:
        mem.close()
    if args.market_type:
        rows = [r for r in rows if r.get("market_type") == args.market_type]

    records = training_records(rows)
    csv_text = to_csv(records)
    if not records:
        print("No settled angles to export yet — let some games finish first.")
        return
    with open(args.out, "w", encoding="utf-8", newline="") as fh:
        fh.write(csv_text)

    cols = csv_text.split("\n", 1)[0].count(",") + 1
    wins = sum(1 for r in records if r.get("outcome") == 1)
    by_type: dict = {}
    for r in records:
        by_type[r.get("market_type")] = by_type.get(r.get("market_type"), 0) + 1
    print(f"✅ Wrote {len(records)} settled angles × {cols} columns → {args.out}")
    print(f"   outcomes: {wins} correct / {len(records)} "
          f"({wins / len(records):.0%} hit rate)")
    print("   by prop type: " + ", ".join(f"{k}={v}" for k, v in
                                           sorted(by_type.items())))


if __name__ == "__main__":
    main()
