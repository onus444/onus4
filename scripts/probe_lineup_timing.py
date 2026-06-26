"""Lineup-timing probe — is the batting order posted an hour before first pitch?

For every game on today's slate it prints, per game: minutes until first pitch,
whether the lineup is posted (and confirmed), and the full batting order with each
hitter's SLOT — the exact thing we'd display next to a total-bases / hits angle.
Run it ~1 hour before games start and read the 'minutes out' column: if the games
that are ~60 min away show a posted order, we can rely on the slot at angle-build
time. Read-only; it only fetches and prints.

Usage:
    python scripts/probe_lineup_timing.py [--date YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _minutes_out(game_datetime: str | None) -> float | None:
    """Minutes from now until first pitch (UTC), or None if unparseable."""
    if not game_datetime:
        return None
    try:
        dt = datetime.fromisoformat(str(game_datetime).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt - datetime.now(timezone.utc)).total_seconds() / 60.0


def _order_str(side: dict | None) -> str:
    order = (side or {}).get("batting_order") or []
    if not order:
        return "—"
    rows = sorted(order, key=lambda e: e.get("order") or 99)
    return " · ".join(
        f"{e.get('order')}.{(e.get('name') or '?').split()[-1]}"
        f"{'(' + e['position'] + ')' if e.get('position') else ''}"
        for e in rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    args = ap.parse_args()

    from config.global_config import GlobalConfig
    from data_sources.mlb_stats_api import MLBStatsAPISource
    from store.market_memory import MarketMemory

    cfg = GlobalConfig()
    mem = MarketMemory(":memory:")
    try:
        stats = MLBStatsAPISource(mem, cfg)
        if not stats.available:
            print("FAIL: MLB-StatsAPI not installed/available")
            return
        games = stats.get_schedule(args.date) or []
        if not games:
            print(f"No games scheduled for {args.date}.")
            return

        print(f"\nLINEUP TIMING — {len(games)} games on {args.date} "
              f"(now {datetime.now().strftime('%I:%M %p')})\n" + "=" * 72)
        posted = 0
        soon_unposted = []          # (minutes_out, matchup) for games < 90 min out
        for g in sorted(games, key=lambda x: x.get("game_datetime") or ""):
            pk = g.get("game_id")
            mins = _minutes_out(g.get("game_datetime"))
            mins_s = f"{mins:+5.0f} min" if mins is not None else "  ?  min"
            matchup = f"{g.get('away_team')} @ {g.get('home_team')}"
            lineup = stats.get_game_lineup(pk) if pk else None
            has = bool((lineup or {}).get("home", {}).get("batting_order")
                       or (lineup or {}).get("away", {}).get("batting_order"))
            confirmed = bool((lineup or {}).get("confirmed"))
            if has:
                posted += 1
            elif mins is not None and mins < 90:
                soon_unposted.append((mins, matchup))

            tag = ("✅ CONFIRMED" if confirmed else
                   "🟡 posted (unconfirmed)" if has else "❌ not posted yet")
            print(f"\n[{mins_s} to first pitch]  {matchup}  (pk {pk})  {tag}")
            if has:
                print(f"    away {g.get('away_team')}: "
                      f"{_order_str((lineup or {}).get('away'))}")
                print(f"    home {g.get('home_team')}: "
                      f"{_order_str((lineup or {}).get('home'))}")

        print("\n" + "=" * 72)
        print(f"SUMMARY: {posted}/{len(games)} games have a lineup posted right "
              "now.")
        if soon_unposted:
            print("Games under 90 min out WITHOUT a posted lineup (the risk "
                  "window):")
            for mins, matchup in sorted(soon_unposted):
                print(f"    {mins:+.0f} min — {matchup}")
        else:
            print("Every game within 90 minutes already has a posted order — the "
                  "slot is reliable at our build window. ✅")
        print("\nRun this ~60 min before games to confirm: do the games that are "
              "~60 min away show a posted order? If yes, we display the slot.\n")
    finally:
        mem.close()


if __name__ == "__main__":
    main()
