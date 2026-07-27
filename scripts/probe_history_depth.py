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


def probe_mlb() -> None:
    """MLB Stats API carries full career splits by season; the question is
    what OUR source will hand back and from which year the columns we price
    on (xwOBA, barrel rate, sprint speed) actually exist."""
    print("\n== MLB / Stats API + Statcast ==")
    try:
        from data_sources import get_source
        api = get_source("mlb_stats_api")
        if api is None:
            print("  mlb_stats_api not registered in this environment.")
            return
        pid = None
        for attr in ("get_player_id", "resolve_player_id"):
            if hasattr(api, attr):
                pid = getattr(api, attr)(MLB_SUBJECT)
                break
        print(f"  subject: {MLB_SUBJECT} → id {pid}")
        if pid is None:
            print("  could not resolve the subject — cannot judge depth.")
            return
        seasons = None
        for attr in ("get_player_season_history", "get_player_yearly_stats",
                     "get_player_career_stats"):
            if hasattr(api, attr):
                seasons = getattr(api, attr)(pid)
                print(f"  {attr}() → {_describe(seasons)}")
                break
        if seasons is None:
            print("  NO per-season history accessor on the source yet — that "
                  "is the gap to close before MLB can weight multiple years.")
        print("  NB: Statcast columns (xwOBA, barrel%, sprint speed) start in "
              "2015; anything earlier has none, so those seasons could only "
              "contribute the plain counting stats.")
    except Exception as exc:  # noqa: BLE001
        print(f"  MLB history probe FAILED: {exc}")


def probe_wnba() -> None:
    print("\n== WNBA / ESPN + WNBA Stats API ==")
    try:
        from data_sources import get_source
        api = get_source("wnba_stats_api") or get_source("espn_api")
        if api is None:
            print("  no WNBA source registered in this environment.")
            return
        print(f"  source: {getattr(api, 'name', api.__class__.__name__)}")
        found = [attr for attr in ("get_player_season_history",
                                   "get_player_career", "gamelog_rows",
                                   "get_player_gamelog")
                 if hasattr(api, attr)]
        print(f"  history accessors present: {found or 'NONE'}")
        print("  NB: the basketball niche prices off GAME LOGS for the current "
              "season only (niches/basketball/minutes.py). Multi-season would "
              "need a per-season accessor; the game-log path stops at the "
              "season boundary.")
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
