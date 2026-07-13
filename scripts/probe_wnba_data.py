"""Probe the live ESPN WNBA endpoints and report what the parsers see.

Run from any box with open egress (Railway shell, your laptop):

    python scripts/probe_wnba_data.py

It fetches today's slate, one game's box lines, one team's roster + injuries,
and one player's game log, printing the parsed records plus coverage notes —
the honest 'did ESPN's undocumented shapes match our defensive parsers' check
before the niche goes live. Read-only; no engine state is touched.
"""

from __future__ import annotations

import sys

sys.path.insert(0, ".")

from data_sources.espn_api import ESPNSource            # noqa: E402
from niches.basketball.espn_data import BasketballData  # noqa: E402
from niches.basketball.league import WNBA               # noqa: E402
from niches.basketball.minutes import (per_minute_rate,  # noqa: E402
                                       project_minutes, stat_stddev)
from niches.basketball.pace_defense import (opponent_factor,  # noqa: E402
                                            team_env)


def main() -> int:
    data = BasketballData(ESPNSource(None), WNBA)
    games = data.slate()
    print(f"slate: {len(games)} game(s) today")
    for g in games:
        print(f"  {g.get('game_id')}  {g.get('away_team')} @ "
              f"{g.get('home_team')}  {g.get('status')}  {g.get('game_datetime')}")
    if not games:
        print("no games today — pass a date inside the season to probe more")
        return 0

    g = games[0]
    lines = data.box_player_lines(g.get("game_id"))
    print(f"\nbox lines for {g.get('game_id')}: {len(lines)} player(s)")
    for ln in lines[:6]:
        print("  ", {k: ln.get(k) for k in ("player", "player_id", "team_id",
                                            "min", "pts", "reb", "ast", "tpm",
                                            "starter", "dnp")})
    missing = sum(1 for ln in lines if ln.get("pts") is None)
    if lines:
        print(f"  coverage: {len(lines) - missing}/{len(lines)} lines carry pts")

    tid = g.get("home_team_id")
    roster = data.roster(tid)
    print(f"\nroster for team {tid}: {len(roster)} player(s)")
    for r in roster[:5]:
        print("  ", r)
    inj = data.team_injuries(tid)
    print(f"injuries for team {tid}: {len(inj)} record(s)")
    for r in inj[:5]:
        print("  ", {k: r.get(k) for k in ("player", "status", "description")})

    pid = next((r.get("player_id") for r in roster if r.get("player_id")), None)
    if pid:
        rows = data.gamelog_rows(pid)
        print(f"\ngamelog for athlete {pid}: {len(rows)} row(s)")
        for r in rows[:5]:
            print("  ", r)
        print("  projected minutes:", project_minutes(rows))
        print("  pts/min:", per_minute_rate(rows, "pts"),
              " pts stddev:", stat_stddev(rows, "pts"))

    # Environment over the last two weeks of finals.
    import datetime
    finals = []
    for back in range(1, 15):
        d = (datetime.date.today()
             - datetime.timedelta(days=back)).strftime("%Y%m%d")
        finals.extend(x for x in data.slate(d)
                      if "FINAL" in str(x.get("status") or "").upper())
    env = team_env(finals)
    print(f"\nteam env over {len(finals)} final(s): {len(env)} team(s)")
    if tid is not None:
        print("  opponent_factor vs home team:", opponent_factor(env, tid))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
