"""Comprehensive MLB data-source probe — "what can we actually get, and what
are we leaving on the table?"

Builds every MLB data source EXACTLY as the orchestrator does (same constructors,
same config), resolves a real game from today's slate, then exercises each source
two ways:

  • USED      — the exact calls the angle pipeline relies on. Confirms the data
                the system needs right now is actually coming through.
  • AVAILABLE — capabilities the sources expose that the system isn't using yet,
                plus a FULL FIELD DUMP of the rich payloads with every field
                marked [USED] or [ unused ] — so we can logically see what extra
                signal is sitting there, unused, that could sharpen angles.

It changes nothing — it only fetches and prints. Read-only.

Usage:
    python scripts/probe_mlb_data.py [--date YYYY-MM-DD] [--game-pk N]
                                     [--hitter "Aaron Judge"]

Notes:
  • Run from the repo root. Uses your real config/env (API keys), so a paid/keyed
    source will light up exactly as it would in production.
  • The Odds API probe may spend ONE consensus credit (it's budget-gated).
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# --------------------------------------------------------------- field maps
# The raw-payload keys the system currently EXTRACTS (best-effort, read from the
# source modules). Everything else a payload carries is available-but-unused.
HITTING_SEASON_USED = {
    "homeRuns", "hits", "atBats", "plateAppearances", "strikeOuts",
    "baseOnBalls", "avg", "obp", "slg", "totalBases", "runs", "rbi"}
PITCHING_SEASON_USED = {
    "era", "whip", "inningsPitched", "homeRuns", "baseOnBalls", "hitByPitch",
    "strikeOuts", "gamesStarted"}
GAMELOG_HITTING_USED = {
    "plateAppearances", "homeRuns", "hits", "atBats", "totalBases",
    "baseOnBalls", "strikeOuts"}
SAVANT_BATTER_XSTATS_USED = {"est_ba", "est_slg", "est_woba"}
SAVANT_BATTER_BARRELS_USED = {"brl_percent", "ev95percent", "avg_hit_speed"}
SAVANT_PITCHER_XSTATS_USED = {"est_woba", "est_ba", "est_slg"}


# ------------------------------------------------------------------- output
def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(f"  {title}")
    print("=" * 78)


def sub(title: str) -> None:
    print(f"\n  --- {title} ---")


def short(value, n: int = 220) -> str:
    s = repr(value)
    return s if len(s) <= n else s[:n] + f"… (+{len(s) - n} chars)"


def ok(label: str, sample="") -> None:
    print(f"  ✅ {label}" + (f"  →  {short(sample)}" if sample != "" else ""))


def bad(label: str, err) -> None:
    print(f"  ❌ {label}  →  {err}")


def na(label: str, msg: str) -> None:
    print(f"  ⚠️  {label}  →  {msg}")


def probe(label: str, fn):
    """Call fn(); print ✅ + a short sample or ❌ + the error. Returns the value
    (or None on failure) so later probes can chain off it."""
    try:
        v = fn()
    except Exception as exc:  # noqa: BLE001 — a probe failure is a finding, not a crash
        bad(label, f"{type(exc).__name__}: {exc}")
        return None
    if v in (None, [], {}, ""):
        na(label, "reachable but EMPTY (no data for this subject yet)")
        return v
    ok(label, v if not isinstance(v, (list, dict)) else f"{type(v).__name__} "
       f"({len(v)} item{'s' if len(v) != 1 else ''})")
    return v


def dump_fields(title: str, row: dict, used: set) -> None:
    """Print every field a payload carries, marking each [USED] or [ unused ], so
    the available-but-unused signal is obvious at a glance."""
    if not isinstance(row, dict) or not row:
        na(title, "no row to inspect")
        return
    print(f"  · {title} — {len(row)} fields "
          f"({len(set(row) & used)} used, {len(set(row) - used)} unused):")
    for k in sorted(row, key=lambda k: (k not in used, k.lower())):
        tag = "[USED]    " if k in used else "[ unused ]"
        print(f"      {tag} {k} = {short(row.get(k), 60)}")


# --------------------------------------------------------------- bootstrap
def build_sources():
    from config.global_config import GlobalConfig
    from data_sources.espn_api import ESPNSource
    from data_sources.mlb_stats_api import MLBStatsAPISource
    from data_sources.open_meteo import OpenMeteoSource
    from data_sources.pybaseball_source import PyBaseballSource
    from data_sources.sportsdataio import SportsDataIOSource
    from data_sources.the_odds_api import TheOddsAPISource
    from store.market_memory import MarketMemory

    cfg = GlobalConfig()
    mem = MarketMemory(":memory:")
    return cfg, mem, {
        "mlb_stats_api": MLBStatsAPISource(mem, cfg),
        "pybaseball": PyBaseballSource(cfg),
        "the_odds_api": TheOddsAPISource(cfg, memory=mem),
        "open_meteo": OpenMeteoSource(cfg),
        "espn_api": ESPNSource(cfg),
        "sportsdataio": SportsDataIOSource(cfg, memory=mem),
    }


def resolve_target(stats, args):
    """Pick a real game (and a starter + a hitter) to probe against."""
    date_str = args.date or datetime.now().strftime("%Y-%m-%d")
    games = stats.get_schedule(date_str) or []
    if not games:
        return None
    game = None
    if args.game_pk:
        game = next((g for g in games if str(g.get("game_id")) ==
                     str(args.game_pk)), None)
    if game is None:
        game = next((g for g in games if g.get("probable_pitcher_home")
                     or g.get("probable_pitcher_away")), games[0])
    return {"date": date_str, "games": len(games), "game": game}


# ------------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date")
    ap.add_argument("--game-pk")
    ap.add_argument("--hitter", default="Aaron Judge")
    args = ap.parse_args()

    cfg, mem, src = build_sources()
    stats = src["mlb_stats_api"]
    pyb = src["pybaseball"]

    hr("0 · SOURCE HEALTH (is each source even reachable / keyed?)")
    for name, s in src.items():
        try:
            h = s.health_check()
            (ok if getattr(h, "healthy", False) else na)(
                name, getattr(h, "detail", "") or
                ("healthy" if getattr(h, "healthy", False) else "unhealthy"))
        except Exception as exc:  # noqa: BLE001
            bad(name, f"{type(exc).__name__}: {exc}")

    target = resolve_target(stats, args)
    if not target:
        hr("NO SLATE")
        print("  No games on the schedule for the date — pass --date YYYY-MM-DD "
              "with a day that has MLB games.")
        return
    g = target["game"]
    pk = g.get("game_id")
    hr(f"TARGET GAME ({target['games']} games on {target['date']})")
    print(f"  {g.get('away_team')} @ {g.get('home_team')}  ·  pk={pk}  ·  "
          f"{g.get('venue')}")
    print(f"  Probables: {g.get('probable_pitcher_away')} (away) vs "
          f"{g.get('probable_pitcher_home')} (home)")

    starter = g.get("probable_pitcher_home") or g.get("probable_pitcher_away")
    starter_id = (g.get("probable_pitcher_home_id")
                  or g.get("probable_pitcher_away_id"))
    home_id, away_id = g.get("home_id"), g.get("away_id")

    # Resolve a hitter from the posted lineup if there is one, else the override.
    lineup = stats.get_game_lineup(pk) if pk else None
    hitter, hitter_id, hitter_team = args.hitter, None, home_id
    if lineup and (lineup.get("home") or {}).get("batting_order"):
        b = lineup["home"]["batting_order"][0]
        hitter, hitter_id = b.get("name") or hitter, b.get("player_id")
        print(f"  Lineup posted ✅ — probing hitter from it: {hitter}")
    else:
        hitter_id = stats.get_player_id(hitter)
        print(f"  Lineup not posted yet — probing hitter override: {hitter}")

    # ============================================================ MLB Stats API
    hr("1 · MLB STATS API  (the backbone — free, no key)")
    sub("USED by the angle pipeline")
    probe("get_schedule (today)", lambda: target["games"])
    probe(f"get_game_lineup(pk={pk})", lambda: lineup)
    probe(f"get_team_season_stats(home={home_id})",
          lambda: stats.get_team_season_stats(home_id))
    pit = probe(f"get_pitcher_season_stats({starter})",
                lambda: stats.get_pitcher_season_stats(starter_id))
    bat = probe(f"get_batter_season_stats({hitter})",
                lambda: stats.get_batter_season_stats(hitter_id))
    probe(f"get_batter_split_vs_hand({hitter}, R)",
          lambda: stats.get_batter_split_vs_hand(hitter_id, "R"))
    probe(f"get_batter_recent_games({hitter})",
          lambda: stats.get_batter_recent_games(hitter_id, limit=5))
    probe(f"get_pitcher_recent_starts({starter})",
          lambda: stats.get_pitcher_recent_starts(starter_id, limit=5))
    probe(f"get_player_profile({hitter}) [bats/throws]",
          lambda: stats.get_player_profile(hitter_id))
    probe(f"get_game_officials(pk={pk}) [umpire]",
          lambda: stats.get_game_officials(pk))

    sub("AVAILABLE but UNUSED")
    probe(f"get_head_to_head({away_id} vs {home_id})",
          lambda: stats.get_head_to_head(away_id, home_id))
    probe(f"get_game_live_state(pk={pk})",
          lambda: stats.get_game_live_state(pk))

    sub("FULL FIELD DUMP — raw season lines (what we extract vs ignore)")
    _raw_statsapi_dumps(starter_id, hitter_id)

    # ============================================================ pybaseball
    hr("2 · PYBASEBALL / BASEBALL SAVANT  (the Statcast lift)")
    sub("USED by the angle pipeline")
    probe(f"get_batter_statcast_profile({hitter}) [xBA/xSLG/barrel]",
          lambda: pyb.get_batter_statcast_profile(hitter))
    probe(f"get_pitcher_statcast_profile({starter}) [xwOBA]",
          lambda: pyb.get_pitcher_statcast_profile(starter))
    probe("get_park_factors()", lambda: pyb.get_park_factors())
    print(f"  · circuit-breaker status: statcast_ok = {pyb.statcast_ok()!r} "
          "(True=in, False=blocked, None=not consulted)")

    sub("AVAILABLE but UNUSED")
    probe(f"get_pitcher_arsenal({starter}) [pitch mix]",
          lambda: pyb.get_pitcher_arsenal(starter))
    probe(f"get_batter_pitch_type_rates({hitter})",
          lambda: pyb.get_batter_pitch_type_rates(hitter))
    probe(f"get_pitcher_advanced({starter}) [FanGraphs xFIP/SIERA]",
          lambda: pyb.get_pitcher_advanced(starter))

    sub("FULL FIELD DUMP — raw Savant leaderboards (what we extract vs ignore)")
    _raw_savant_dumps(hitter, starter)

    # ============================================================ ESPN
    hr("3 · ESPN  (AVAILABLE, currently UNUSED for angles)")
    espn = src["espn_api"]
    sb = probe("get_scoreboard(today)", lambda: espn.get_scoreboard())
    espn_team = None
    if isinstance(sb, list) and sb:
        espn_team = (sb[0].get("home_id") or sb[0].get("home_team_id")
                     or sb[0].get("home"))
    if espn_team:
        probe(f"get_team_injuries({espn_team}) ← who's hurt/out",
              lambda: espn.get_team_injuries(espn_team))
        probe(f"get_team_depth_chart({espn_team}) ← who actually plays",
              lambda: espn.get_team_depth_chart(espn_team))
    else:
        na("ESPN team id", "couldn't resolve an ESPN team id from the scoreboard "
           "shape — inspect get_scoreboard output above")

    # ============================================================ weather + odds
    hr("4 · WEATHER & MARKET LINES")
    meteo = src["open_meteo"]
    probe("open_meteo.get_current_weather(Yankee Stadium ~40.83,-73.93)",
          lambda: meteo.get_current_weather(40.8296, -73.9262))
    odds = src["the_odds_api"]
    print(f"  · Odds API player-prop markets we REQUEST: "
          f"{getattr(cfg, 'the_odds_api_player_prop_markets', None)}")
    probe("the_odds_api.health_check()", lambda: odds.health_check())
    na("Odds API — more markets exist",
       "batter_strikeouts, batter_rbis, batter_runs_scored, batter_singles, "
       "pitcher_outs, pitcher_hits_allowed, pitcher_walks — all available, "
       "none requested.")

    _summary()


def _raw_statsapi_dumps(starter_id, hitter_id) -> None:
    try:
        import statsapi  # type: ignore
    except Exception as exc:  # noqa: BLE001
        na("raw statsapi dump", f"MLB-StatsAPI not importable: {exc}")
        return

    def _first_stat(pid, group):
        data = statsapi.player_stat_data(pid, group=group, type="season")
        for s in (data or {}).get("stats", []):
            st = s.get("stats") or s.get("stat")
            if st:
                return st
        return {}

    if hitter_id:
        try:
            dump_fields("HITTING season line", _first_stat(hitter_id, "hitting"),
                        HITTING_SEASON_USED)
        except Exception as exc:  # noqa: BLE001
            bad("hitting season dump", exc)
    if starter_id:
        try:
            dump_fields("PITCHING season line",
                        _first_stat(starter_id, "pitching"),
                        PITCHING_SEASON_USED)
        except Exception as exc:  # noqa: BLE001
            bad("pitching season dump", exc)


def _raw_savant_dumps(hitter: str, starter: str) -> None:
    try:
        import pybaseball  # type: ignore
    except Exception as exc:  # noqa: BLE001
        na("raw Savant dump", f"pybaseball not importable: {exc}")
        return
    season = datetime.now().year
    for fn_name, used in (
            ("statcast_batter_expected_stats", SAVANT_BATTER_XSTATS_USED),
            ("statcast_batter_exitvelo_barrels", SAVANT_BATTER_BARRELS_USED),
            ("statcast_pitcher_expected_stats", SAVANT_PITCHER_XSTATS_USED)):
        fn = getattr(pybaseball, fn_name, None)
        if not callable(fn):
            na(fn_name, "not in this pybaseball version")
            continue
        try:
            df = fn(season)
            rows = df.to_dict(orient="records") if df is not None else []
            dump_fields(f"{fn_name} (first row of {len(rows)})",
                        rows[0] if rows else {}, used)
        except Exception as exc:  # noqa: BLE001
            bad(fn_name, f"{type(exc).__name__}: {exc}  "
                "(a 403 here = the source is blocking us)")


def _summary() -> None:
    hr("SUMMARY — unused signal that could sharpen angles")
    for line in [
        "ESPN injuries / depth charts — know who's actually playing & who's hurt "
        "(removes scratched/benched players, the single biggest angle-quality win).",
        "Savant pitch-arsenal whiff% — restores the pitcher-K Statcast factor that "
        "FanGraphs used to give (we currently degrade it to neutral).",
        "Savant sprint speed & baserunning — extra-base & steal propensity, direct "
        "signal for total-bases / hits angles.",
        "Raw statsapi rate fields (BB%, K%, ISO, GO/AO, OPS, BABIP) — already in "
        "the season payload we fetch, just not extracted.",
        "Weather (wind/temperature) for outdoor parks — a real HR / total-bases "
        "swing we fetch but don't feed the models.",
        "Head-to-head batter-vs-pitcher history — the matchup the models could "
        "shrink toward.",
        "More Odds API prop markets (strikeouts, RBIs, runs, outs) — more angle "
        "types and more market anchors.",
    ]:
        print(f"  • {line}")
    print("\n  Legend: ✅ data flowing · ⚠️ reachable-but-empty/unknown · "
          "❌ blocked/failed · [USED]/[ unused ] field annotations above.\n")


if __name__ == "__main__":
    main()
