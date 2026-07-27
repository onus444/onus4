"""How far back does each sport's player history actually go?

Single responsibility: ask every sport's own source how many completed seasons
it will hand us for one real player, and which stats each of those seasons
carries. Reports only — changes nothing, prices nothing, writes nothing.

Why it matters. EPL now builds its priors from SEVERAL completed seasons,
recency-weighted, which fixed two things at once: the model stays sighted
through the season rollover (when the current-season counters reset to zero),
and a young player with one thin season becomes honestly priceable instead of
falling back to a positional constant and abstaining.

Doing the same for MLB and WNBA needs one fact per sport that no amount of
reading the code can settle: how deep is the well, and where do the columns
start? A stat a season never published must never be read as a zero
(CLAUDE.md RULE 1 corollary 4), so this prints the per-season availability
rather than assuming a cutoff.

    python scripts/probe_history_depth.py            # all three
    python scripts/probe_history_depth.py --sport mlb
"""

from __future__ import annotations

import argparse
import sys

sys.path.insert(0, ".")     # run from the repo root, like the other probes

# A known, long-tenured subject per sport — someone whose history is deep
# enough that a short answer means the SOURCE is shallow, not the player.
EPL_SUBJECT = "Haaland"
MLB_SUBJECT = "Aaron Judge"
WNBA_SUBJECT = "A'ja Wilson"


def probe_epl() -> None:
    print("\n== EPL / FPL element-summary (history_past) ==")
    try:
        import requests
        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0 (onus4)"})
        boot = s.get("https://fantasy.premierleague.com/api/bootstrap-static/",
                     timeout=25).json()
        els = boot.get("elements") or []
        who = next((e for e in els
                    if EPL_SUBJECT.lower() in str(e.get("web_name", "")).lower()),
                   None) or max(els, key=lambda e: e.get("minutes") or 0)
        summ = s.get("https://fantasy.premierleague.com/api/element-summary/"
                     f"{who.get('id')}/", timeout=25).json()
        past = summ.get("history_past") or []
        print(f"  subject: {who.get('web_name')} · {len(past)} completed "
              f"season(s) available")
        for row in past:
            goals = row.get("goals_scored") or 0
            xg = row.get("expected_goals")
            try:
                has_xg = xg is not None and not (float(xg) == 0.0 and goals > 0)
            except (TypeError, ValueError):
                has_xg = False
            print(f"    {str(row.get('season_name')):>8}  "
                  f"{row.get('minutes') or 0:>5} min · {goals:>2}G · "
                  f"xG {'yes' if has_xg else 'NOT PUBLISHED'}")
        print("  → the multi-season prior store already reads this.")
    except Exception as exc:  # noqa: BLE001 — a probe reports, never crashes
        print(f"  EPL history probe FAILED: {exc}")


def _mlb_source():
    """Build the Stats API source directly. The shared registry is populated
    by the running app, not on import, so a bare script has to construct its
    own — the same thing scripts/probe_mlb_data.py does."""
    from config.global_config import GlobalConfig
    from data_sources.mlb_stats_api import MLBStatsAPISource
    from store.market_memory import MarketMemory
    return MLBStatsAPISource(MarketMemory(":memory:"), GlobalConfig())


def _wnba_source():
    from config.global_config import GlobalConfig
    from data_sources.espn_api import ESPNSource
    return ESPNSource(GlobalConfig())


def probe_mlb() -> None:
    """MLB Stats API carries full career splits by season; the question is
    what OUR source will hand back and from which year the columns we price
    on (xwOBA, barrel rate, sprint speed) actually exist."""
    print("\n== MLB / Stats API + Statcast ==")
    try:
        api = _mlb_source()
        # The structural question first, because it answers offline: can the
        # source be ASKED for an older season at all? Reported unconditionally
        # — an earlier version of this probe hid it behind a resolved player
        # id, which made a working accessor look like a missing one.
        import inspect
        print("  per-season accessors:")
        for attr in ("get_batter_season_stats", "get_pitcher_season_stats",
                     "get_batter_recent_games", "get_pitcher_recent_starts"):
            if not hasattr(api, attr):
                print(f"    {attr:30} MISSING")
                continue
            sig = inspect.signature(getattr(api, attr))
            ok = "season" in sig.parameters
            print(f"    {attr:30} {'takes season ✓' if ok else 'NO season arg'}"
                  f"  {sig}")

        pid = api.get_player_id(MLB_SUBJECT) \
            if hasattr(api, "get_player_id") else None
        print(f"  subject: {MLB_SUBJECT} → id {pid}")
        if pid is None:
            print("    (couldn't resolve live — the signatures above still "
                  "answer whether multi-season is REACHABLE)")
            return
        for season in (None, 2024, 2022, 2019, 2015):
            print(f"    season={season!s:>6} → "
                  f"{_describe(api.get_batter_season_stats(pid, season=season))}")
        print("  NB: Statcast columns (xwOBA, barrel%, sprint speed) start in "
              "2015; earlier seasons have none, so they could only contribute "
              "the plain counting stats.")
    except Exception as exc:  # noqa: BLE001
        print(f"  MLB history probe FAILED: {exc}")


def probe_wnba() -> None:
    print("\n== WNBA / ESPN + WNBA Stats API ==")
    try:
        from niches.basketball.espn_data import BasketballData
        from niches.basketball.league import WNBA
        api = _wnba_source()
        data = BasketballData(api, WNBA)
        print(f"  source: {api.name} · adapter accessors: "
              f"{sorted(a for a in dir(data) if not a.startswith('_'))}")
        # Does the game-log read take a season at all? That is the question:
        # the niche prices off the CURRENT season's logs, and multi-season
        # needs either a season argument or a per-season endpoint.
        import inspect
        if hasattr(data, "gamelog_rows"):
            sig = inspect.signature(data.gamelog_rows)
            print(f"  gamelog_rows{sig}")
            takes_season = "season" in sig.parameters
            print(f"  → can request an OLDER season: "
                  f"{'yes' if takes_season else 'NO — current season only'}")
        print("  NB: niches/basketball/minutes.py projects from the current "
              "season's game logs. Multi-season here is a new source "
              "capability, not just a weighting change.")
    except Exception as exc:  # noqa: BLE001
        print(f"  WNBA history probe FAILED: {exc}")


def _describe(value) -> str:
    if value is None:
        return "None"
    if isinstance(value, list):
        return f"{len(value)} row(s); first = {value[0] if value else '—'}"
    if isinstance(value, dict):
        return f"dict with keys {sorted(value)[:12]}"
    return repr(value)[:200]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sport", choices=("epl", "mlb", "wnba"),
                    help="probe just one sport (default: all three)")
    args = ap.parse_args()
    runners = {"epl": probe_epl, "mlb": probe_mlb, "wnba": probe_wnba}
    for name, run in runners.items():
        if args.sport in (None, name):
            run()
    print("\nWhat to do with this: a sport can weight N seasons only as far "
          "back as its source goes AND only for the stats each season "
          "actually published. Anything unpublished stays out of the average "
          "rather than entering it as a zero.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
