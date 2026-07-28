"""Backfill the match-harvest stores from a season already played.

Single responsibility: walk a range of past dates, find the finished matches,
and hand each one to the same harvest the live scan uses. Nothing here
computes anything — it only replays history through the existing recorders.

Why it exists. The harvest learns from finished matches as they happen, which
means a store that ships in October knows nothing until roughly December —
the shot props would stay silent for two months while the data sat in ESPN's
archive the whole time. One run of this closes that gap.

Safe to re-run. Every recorder is idempotent by match id, so a second pass
over the same dates records nothing and costs only the (cached) fetches.

    python scripts/backfill_soccer_history.py --days 120
    python scripts/backfill_soccer_history.py --from 20250815 --to 20260524
    python scripts/backfill_soccer_history.py --days 30 --dry-run
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")     # run from the repo root, like the other scripts


def _dates(args) -> list[str]:
    """The ESPN-style YYYYMMDD stamps to walk, oldest first."""
    if args.start and args.end:
        start = datetime.strptime(args.start, "%Y%m%d")
        end = datetime.strptime(args.end, "%Y%m%d")
    else:
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=args.days)
    out, day = [], start
    while day <= end:
        out.append(day.strftime("%Y%m%d"))
        day += timedelta(days=1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=120,
                    help="how far back to walk (default 120)")
    ap.add_argument("--from", dest="start", help="start date YYYYMMDD")
    ap.add_argument("--to", dest="end", help="end date YYYYMMDD")
    ap.add_argument("--db", default="market_memory.db",
                    help="the store to write into")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what WOULD be harvested, write nothing")
    args = ap.parse_args()

    from config.global_config import GlobalConfig
    from data_sources.espn_api import ESPNSource
    from niches.soccer.espn_data import SoccerData
    from niches.soccer.league import EPL
    from niches.soccer.match_harvest import RECORDERS, harvest, load
    from niches.soccer.niche import SoccerNiche
    from niches.soccer.shot_history import players_covered
    from store.market_memory import MarketMemory

    cfg = GlobalConfig()
    mem = MarketMemory(":memory:" if args.dry_run else args.db)
    data = SoccerData(ESPNSource(cfg), EPL)
    sport = EPL.key

    try:
        dates = _dates(args)
        print(f"walking {len(dates)} day(s): {dates[0]} … {dates[-1]}"
              f"{'  (DRY RUN — nothing written)' if args.dry_run else ''}")
        finals, seen = [], set()
        for i, stamp in enumerate(dates, 1):
            for game in data.slate(stamp) or []:
                gid = str(game.get("game_id") or "")
                if gid and gid not in seen \
                        and SoccerNiche._game_state(game) == "final":
                    seen.add(gid)
                    finals.append(game)
            if i % 20 == 0 or i == len(dates):
                print(f"  scanned {i}/{len(dates)} days · "
                      f"{len(finals)} finished match(es) found")
        if not finals:
            print("no finished matches in that window — nothing to backfill.")
            return 0

        # The harvest caps its fetches per pass on purpose (a live scan should
        # never make a hundred requests); a backfill is the one place we WANT
        # the whole window, so drive it in successive passes until it stops
        # making progress.
        before = {name: len(load(mem, sport, name).get("seen") or [])
                  for name in RECORDERS}
        while True:
            stores = harvest(mem, sport, data, finals)
            done = all(len(stores[name].get("seen") or []) >= len(finals)
                       for name in RECORDERS)
            counts = {n: len(stores[n].get("seen") or []) for n in RECORDERS}
            print(f"  harvested {counts}")
            if done or counts == before:
                break
            before = counts

        print("\nresult:")
        for name in RECORDERS:
            store = load(mem, sport, name)
            print(f"  {name:14} {len(store.get('seen') or []):>4} match(es)")
        shots = load(mem, sport, "shot_history")
        print(f"  players with a usable shot rate: {players_covered(shots)}")
        if args.dry_run:
            print("\n(dry run — the real store was not touched)")
        return 0
    finally:
        mem.close()


if __name__ == "__main__":
    sys.exit(main())
