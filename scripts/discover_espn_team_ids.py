"""One-shot helper: discover ESPN MLB team ids and match them to KNOWN_TEAMS.

ESPN uses different team ids than the MLB Stats API. This script hits ESPN's
public MLB teams endpoint, matches each ESPN team to a curated KNOWN_TEAMS entry
by abbreviation / name, and prints a ``team_id -> espn_team_id`` mapping plus any
mismatches. Run it once in a networked environment and reconcile the output with
the ``espn_team_id`` values already baked into ``niches/mlb/known_teams.py``
(populated from the standard ESPN 1-30 mapping).

    python scripts/discover_espn_team_ids.py

It is intentionally dependency-free (stdlib urllib) and read-only — it changes
nothing, only prints. The endpoint is undocumented and may drift; a failure here
is informational, never load-bearing.
"""

from __future__ import annotations

import json
import sys
import urllib.request

# Import the curated crosswalk so we can match ESPN teams back to Stats-API ids.
sys.path.insert(0, ".")
from niches.mlb.known_teams import KNOWN_TEAMS, _TEAM_META, known_team  # noqa: E402

_URL = ("https://site.api.espn.com/apis/site/v2/sports/baseball/mlb/teams")


def main() -> int:
    req = urllib.request.Request(_URL, headers={"User-Agent": "onus4/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001 — informational tool, never crash CI
        print(f"ESPN fetch failed ({exc}). The endpoint is undocumented and may "
              "be geo/rate blocked; rerun from a normal network.")
        return 1

    teams = (((data.get("sports") or [{}])[0].get("leagues") or [{}])[0]
             .get("teams") or [])
    print(f"{'ESPN id':>8}  {'abbr':<5} {'name':<28} {'StatsAPI':>9} {'match'}")
    discovered: dict[int, int] = {}
    misses: list[str] = []
    for entry in teams:
        t = entry.get("team", {}) or {}
        espn_id = t.get("id")
        abbr = t.get("abbreviation", "")
        name = t.get("displayName", "")
        curated = known_team(abbr) or known_team(name)
        stats_id = curated[0] if curated else None
        status = "OK" if stats_id else "NO MATCH"
        if stats_id:
            discovered[stats_id] = int(espn_id)
        else:
            misses.append(f"{abbr} / {name}")
        print(f"{str(espn_id):>8}  {abbr:<5} {name:<28} {str(stats_id):>9} {status}")

    print("\nDiscovered team_id -> espn_team_id:")
    print(json.dumps(discovered, indent=2, sort_keys=True))

    # Reconcile against what's already baked into known_teams.py.
    print("\nDiscrepancies vs known_teams._TEAM_META:")
    any_diff = False
    for stats_id, espn_id in sorted(discovered.items()):
        baked = (_TEAM_META.get(stats_id) or {}).get("espn_team_id")
        if baked != espn_id:
            any_diff = True
            print(f"  team_id {stats_id}: baked={baked} discovered={espn_id}")
    if not any_diff:
        print("  none — baked-in mapping matches ESPN.")
    if misses:
        print("\nUnmatched ESPN teams (investigate):", ", ".join(misses))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
