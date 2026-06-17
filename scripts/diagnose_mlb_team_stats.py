"""Diagnostic for MLB Stats API team-stats fetches.

The MLB match-winner / total-runs / series-winner models report 'team row has
no stats blocks' for the Brewers (team 158) and likely others. This script
probes the MLB Stats API directly with several parameter combinations and dumps
exactly what each returns, so the actual response shape — not a guess — drives
the fix.

It is standalone: it depends only on the ``MLB-StatsAPI`` library (imported as
``statsapi``) and the standard library. It changes nothing and only prints.

Usage:
    python scripts/diagnose_mlb_team_stats.py
"""

from __future__ import annotations

import sys
from datetime import datetime
from pprint import pformat

try:
    import statsapi  # type: ignore
except ImportError:
    print("FAIL: MLB-StatsAPI library not installed")
    print("Run: pip install MLB-StatsAPI")
    sys.exit(1)


# Known teams that should have data well into the season: Yankees (147),
# Brewers (158, the reported failure), Dodgers (119).
TEST_TEAMS = [
    (147, "New York Yankees"),
    (158, "Milwaukee Brewers"),
    (119, "Los Angeles Dodgers"),
]


def _short(value, n: int = 600) -> str:
    """A length-capped repr so a giant payload doesn't flood the terminal."""
    s = repr(value)
    return s if len(s) <= n else s[:n] + f"… (+{len(s) - n} chars)"


def probe(team_id: int, team_name: str) -> None:
    print(f"\n{'=' * 70}")
    print(f"TEAM {team_id}: {team_name}")
    print(f"{'=' * 70}")

    current_year = datetime.now().year

    # Probe 1: bare team metadata — confirms the id resolves at all.
    print(f"\n--- Probe 1: statsapi.get('team', {{'teamId': {team_id}}}) ---")
    try:
        result = statsapi.get("team", {"teamId": team_id})
        if isinstance(result, dict):
            print(f"OK. Keys: {list(result.keys())}")
            teams = result.get("teams") or []
            print(f"  teams count: {len(teams)}")
            if teams:
                print(f"  team[0] keys: {list(teams[0].keys())}")
        else:
            print(f"OK. Type: {type(result)}")
    except Exception as e:  # noqa: BLE001 — a diagnostic surfaces every failure
        print(f"FAIL: {e}")

    # Probe 2: the library's team_stats convenience wrapper (string output).
    print(f"\n--- Probe 2: statsapi.team_stats(teamId={team_id}, "
          f"season={current_year}, group='hitting', stats='season') ---")
    try:
        result = statsapi.team_stats(
            teamId=team_id, season=current_year, group="hitting",
            stats="season")
        print(f"OK. Type: {type(result)}")
        print(f"  Repr (first 500 chars): {repr(result)[:500]}")
    except Exception as e:  # noqa: BLE001
        print(f"FAIL: {e}")

    # Probe 3: the dedicated team_stats REST endpoint, current season.
    print(f"\n--- Probe 3: statsapi.get('team_stats', "
          f"{{teamId,stats=season,group=hitting,season={current_year}}}) ---")
    _dump_team_stats_endpoint(team_id, current_year)

    # Probe 4: the SAME endpoint for last season — a sanity check that the call
    # shape works at all and isolates 'current season missing' from 'call wrong'.
    print(f"\n--- Probe 4: same team_stats endpoint, season={current_year - 1} "
          "(sanity check) ---")
    try:
        result = statsapi.get("team_stats", {
            "teamId": team_id, "stats": "season", "group": "hitting",
            "season": current_year - 1,
        })
        stats = (result or {}).get("stats") if isinstance(result, dict) else None
        if stats and stats[0].get("splits"):
            print(f"  {current_year - 1} has data: YES "
                  f"(splits={len(stats[0]['splits'])})")
        else:
            print(f"  {current_year - 1} has data: NO")
    except Exception as e:  # noqa: BLE001
        print(f"FAIL: {e}")

    # Probe 5: the EXACT call onus4's wrapper makes — the 'teams' endpoint with a
    # season-stats hydrate. This is the one emitting 'team row has no stats
    # blocks', so we reproduce it verbatim to see whether the hydrate populates
    # team['stats'] for the current season.
    print(f"\n--- Probe 5: WRAPPER-EXACT — statsapi.get('teams', "
          f"{{teamIds={team_id}, sportId=1, season={current_year}, "
          "hydrate=stats(group=[hitting],type=[season],season=...)}) ---")
    _dump_wrapper_exact(team_id, current_year)


def _dump_team_stats_endpoint(team_id: int, season: int) -> None:
    try:
        result = statsapi.get("team_stats", {
            "teamId": team_id, "stats": "season", "group": "hitting",
            "season": season,
        })
    except Exception as e:  # noqa: BLE001
        print(f"FAIL: {e}")
        return
    if not isinstance(result, dict):
        print(f"OK. Type: {type(result)} (unexpected — not a dict)")
        return
    print(f"OK. Keys: {list(result.keys())}")
    stats = result.get("stats") or []
    print(f"  stats count: {len(stats)}")
    for i, stat_group in enumerate(stats[:2]):
        print(f"  stats[{i}] keys: {list(stat_group.keys())}")
        splits = stat_group.get("splits", []) or []
        print(f"  stats[{i}].splits count: {len(splits)}")
        if splits:
            print(f"  stats[{i}].splits[0] keys: {list(splits[0].keys())}")
            stat_dict = splits[0].get("stat", {}) or {}
            print(f"  stats[{i}].splits[0].stat keys (first 10): "
                  f"{list(stat_dict.keys())[:10]}")
            for key in ("runs", "gamesPlayed", "ops", "avg"):
                if key in stat_dict:
                    print(f"    {key}: {stat_dict[key]}")


def _dump_wrapper_exact(team_id: int, season: int) -> None:
    """Replicate MLBStatsAPISource._team_stat_split exactly and report each layer
    so we can see precisely where it diverges from the working endpoint."""
    group = "hitting"
    params = {
        "teamIds": team_id, "sportId": 1, "season": season,
        "hydrate": f"stats(group=[{group}],type=[season],season={season})",
    }
    print(f"  params: {params}")
    try:
        resp = statsapi.get("teams", params)
    except Exception as e:  # noqa: BLE001
        print(f"FAIL: {e}")
        return
    if not isinstance(resp, dict):
        print(f"  unexpected response type: {type(resp)}")
        return
    print(f"  response keys: {list(resp.keys())}")
    teams = resp.get("teams") or []
    print(f"  teams count: {len(teams)}")
    if not teams:
        print("  -> no team rows (matches 'returned no team rows' warning)")
        return
    t = teams[0]
    print(f"  team[0] keys: {list(t.keys())}")
    blocks = t.get("stats") or []
    print(f"  team[0]['stats'] block count: {len(blocks)}")
    if not blocks:
        print("  -> EMPTY stats blocks (this is the 'no stats blocks' warning). "
              "The hydrate did not populate season stats on the team row.")
        return
    for i, block in enumerate(blocks):
        grp = ((block.get("group") or {}).get("displayName") or "").lower()
        splits = block.get("splits") or []
        print(f"  block[{i}] group={grp!r} splits={len(splits)}")
        if splits:
            stat_dict = splits[0].get("stat", {}) or {}
            print(f"    split[0].stat keys (first 10): "
                  f"{list(stat_dict.keys())[:10]}")
            for key in ("runs", "gamesPlayed", "ops"):
                if key in stat_dict:
                    print(f"      {key}: {stat_dict[key]}")
    print(f"  (full team[0] first 600 chars: {pformat(t)[:600]})")


def main() -> int:
    print("=" * 70)
    print("MLB Stats API Team Stats Diagnostic")
    print(f"Library version: {getattr(statsapi, '__version__', 'unknown')}")
    print(f"Current year: {datetime.now().year}")
    print("=" * 70)

    for team_id, team_name in TEST_TEAMS:
        probe(team_id, team_name)

    print("\n" + "=" * 70)
    print("Diagnostic complete.")
    print("=" * 70)
    print("""
INTERPRETATION GUIDE:

- Probe 5 is the call our wrapper actually makes. If it shows 'EMPTY stats
  blocks' while Probe 3 (the dedicated team_stats endpoint) returns real splits
  for the same season, the bug is the WRAPPER's hydrate query — switch
  _team_stat_split to the team_stats endpoint shape Probe 3 uses.

- If Probe 3 shows 'stats count: 0' / 'splits count: 0' for the current year but
  Probe 4 shows last-year data: the call shape is correct but current-season
  data isn't available (genuinely missing, or the season/date is wrong).

- If Probe 3 succeeds with a populated 'runs' field: the data IS there; compare
  what the wrapper reads (Probe 5) against it to find the parsing divergence.

- If every probe errors or returns empty: the library may be broken against the
  current API, or there's a network issue.

Share this output back and we'll write the parsing fix from the real shape.
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
