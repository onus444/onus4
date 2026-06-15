"""Diagnostic for the PandaScore data source.

The PandaScore issue (S4 data) needs human eyes before code can act on it —
the failure mode (no upcoming CS2 matches) could be a missing key, a plan tier
that excludes CS2, or simply no scheduled events. This standalone script tells
the operator which.

Checks:
  1. Is the API key configured?
  2. Does the key authenticate?
  3. What does the plan / rate limit look like?
  4. Can we fetch upcoming CS2 matches?
  5. Can we resolve a known team (Natus Vincere)?
  6. Are responses fresh?

Usage:
    python scripts/diagnose_pandascore.py

Prints a detailed report to stdout. Exit code 0 if the critical checks pass,
1 if any failed. Depends only on data_sources/pandascore.py (SRP: it is a thin
operator tool over the existing source, not a parallel client).
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Make the repo root importable when run directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from data_sources.pandascore import PandaScoreSource  # noqa: E402

try:
    from config.global_config import GlobalConfig  # noqa: E402
except Exception:  # noqa: BLE001 — the source also reads the env var directly
    GlobalConfig = None


def main() -> int:
    print("=" * 60)
    print("PandaScore Diagnostic")
    print("=" * 60)

    config = GlobalConfig() if GlobalConfig is not None else None
    source = PandaScoreSource(config)

    # Check 1: key present.
    api_key = source.api_key or os.environ.get("PANDASCORE_API_KEY", "")
    if not api_key:
        print("FAIL: PANDASCORE_API_KEY not set (env or config). The CS2 niche "
              "is running on the offline sample feed.")
        print("=" * 60)
        return 1
    print(f"OK: API key set (length {len(api_key)})")

    failed = False

    # Check 2: auth / reachability.
    health = source.health_check()
    if not health.healthy:
        print(f"FAIL: auth/health check failed: {health.detail}")
        print("=" * 60)
        return 1
    print(f"OK: auth works ({health.latency_ms:.0f} ms)")

    # Check 3: plan / rate limit.
    plan = source.get_plan_info()
    print(f"INFO: plan = {plan.get('name', 'unknown')}")
    print(f"INFO: rate limit = {plan.get('rate_limit', 'unknown')}")
    if plan.get("rate_limit_remaining") is not None:
        print(f"INFO: rate limit remaining = {plan['rate_limit_remaining']}")

    # Check 4: upcoming CS2 matches.
    matches = source.get_cs2_matches(per_page=10)
    print(f"INFO: upcoming CS2 matches in window: {len(matches)}")
    if not matches:
        print("WARN: no upcoming CS2 matches found — either no events "
              "scheduled or the plan doesn't include this data.")

    # Check 5: known team lookup.
    navi = source.search_teams("Natus Vincere")
    if navi:
        print(f"OK: NAVI lookup returned {len(navi)} team(s): "
              f"{', '.join(t['name'] for t in navi[:3])}")
    else:
        print("FAIL: NAVI lookup returned empty — data-access/plan issue.")
        failed = True

    # Check 6: freshness.
    if matches:
        stamps = [m.get("played_at") for m in matches if m.get("played_at")]
        if stamps:
            newest = datetime.fromtimestamp(max(stamps), tz=timezone.utc)
            print(f"INFO: newest match timestamp in window: "
                  f"{newest.isoformat()}")

    print("=" * 60)
    if failed:
        print("RESULT: one or more checks FAILED — see above.")
        return 1
    print("RESULT: all critical checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
