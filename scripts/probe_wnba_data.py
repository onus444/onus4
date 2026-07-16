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

    # Environment over the last two weeks of finals (also gives us a real
    # FINAL game to verify the box-score parser, which a SCHEDULED game can't).
    import datetime
    finals = []
    for back in range(1, 15):
        d = (datetime.date.today()
             - datetime.timedelta(days=back)).strftime("%Y%m%d")
        finals.extend(x for x in data.slate(d)
                      if "FINAL" in str(x.get("status") or "").upper())

    if finals:
        fg = finals[0]
        flines = data.box_player_lines(fg.get("game_id"))
        print(f"\nFINAL box lines for {fg.get('game_id')} "
              f"({fg.get('away_team')} @ {fg.get('home_team')}): "
              f"{len(flines)} player(s)")
        for ln in flines[:6]:
            print("  ", {k: ln.get(k) for k in ("player", "player_id", "min",
                                                "pts", "reb", "ast", "tpm",
                                                "starter", "dnp")})
        played = [ln for ln in flines if ln.get("min")]
        with_pts = sum(1 for ln in played if ln.get("pts") is not None)
        if played:
            print(f"  coverage: {with_pts}/{len(played)} played lines carry pts")

    # Game log — probe an ESTABLISHED player (most minutes in the FINAL box),
    # not roster[0] (often a rookie/two-way with a thin log).
    pid = None
    if finals and flines:
        top = max((ln for ln in flines if ln.get("min")),
                  key=lambda ln: ln.get("min") or 0.0, default=None)
        if top:
            pid = top.get("player_id")
            print(f"\nprobing gamelog for {top.get('player')} "
                  f"({top.get('min')} min in that final)")
    if pid is None:
        pid = next((r.get("player_id") for r in roster if r.get("player_id")),
                   None)
    if pid:
        rows = data.gamelog_rows(pid)
        print(f"gamelog for athlete {pid}: {len(rows)} row(s)")
        for r in rows[:5]:
            print("  ", r)
        print("  projected minutes:", project_minutes(rows))
        print("  pts/min:", per_minute_rate(rows, "pts"),
              " pts stddev:", stat_stddev(rows, "pts"))
        if not rows:
            # Shape autopsy so a future drift is one glance to diagnose.
            raw = ESPNSource(None).get_athlete_gamelog(
                pid, sport=WNBA.espn_sport, league=WNBA.espn_league)
            print("  RAW gamelog top-level keys:", sorted(raw.keys()))
            sts = raw.get("seasonTypes") or []
            print("  seasonTypes:", len(sts))
            if sts:
                cats = sts[0].get("categories") or []
                print("   [0] keys:", sorted(sts[0].keys()),
                      " categories:", len(cats))
                if cats:
                    print("   [0].categories[0] keys:", sorted(cats[0].keys()),
                          " events:", len(cats[0].get("events") or []))
            print("  labels:", raw.get("labels"))
            print("  names:", raw.get("names"))

    env = team_env(finals)
    print(f"\nteam env over {len(finals)} final(s): {len(env)} team(s)")
    if tid is not None:
        print("  opponent_factor vs home team:", opponent_factor(env, tid))

    _probe_prop_consensus()
    _probe_v2_sources()
    return 0


def _probe_v2_sources() -> None:
    """Live reachability for the v2 factor substrate: the official WNBA Stats
    API (stats.wnba.com throttles some cloud IPs — this is the definitive
    check) and RotoWire's defense-vs-position page. Either being dark is FINE
    (factors stay neutral; the ESPN box fallback carries the per-stat env) —
    this just tells you which providers Railway can actually see."""
    print("\n--- v2 factor sources ---")
    try:
        from data_sources.wnba_stats_api import WNBAStatsAPISource
        rows = WNBAStatsAPISource(None).get({"kind": "team_opponent"})
        print(f"  wnba_stats_api team_opponent: {len(rows)} team row(s)")
        if rows:
            r = rows[0]
            print("   ", {k: r.get(k) for k in ("TEAM_NAME", "GP", "OPP_PTS",
                                                "OPP_REB", "OPP_AST",
                                                "OPP_FG3M")})
        else:
            print("    (dark — likely the host throttling this cloud IP; the "
                  "ESPN box-total fallback carries the per-stat env)")
    except Exception as exc:  # noqa: BLE001
        print("  wnba_stats_api failed:", str(exc)[:120])
    try:
        from data_sources.rotowire_wnba import RotoWireWNBASource
        src = RotoWireWNBASource(None)
        raw = src.fetch({})
        rows = src.normalize(raw)
        print(f"  rotowire_wnba dvp: {len(rows)} row(s)  "
              f"http={raw.get('status')}")
        for r in rows[:3]:
            print("   ", {k: r.get(k) for k in ("team", "position", "pts",
                                                "reb", "ast", "fg3m")})
        if not rows:
            html = raw.get("html") or ""
            # Shape autopsy: enough to adapt the parser from one paste.
            print(f"    autopsy: {len(html)} bytes, tables={html.count('<table')},"
                  f" scripts={html.count('<script')}")
            i = html.lower().find("opp")
            if i >= 0:
                print("    sample:", " ".join(html[i:i + 240].split())[:240])
    except Exception as exc:  # noqa: BLE001
        print("  rotowire_wnba failed:", str(exc)[:120])
    print("  (when either source is dark, the ESPN box-total fallback carries "
          "the per-stat env + team_base; positional factor stays neutral)")


def _probe_prop_consensus() -> None:
    """Does The Odds API actually return WNBA player-prop lines? This is the
    difference between 'firmed calibrated_prob' and 'early read forever' — an
    angle only calibrates when a book quotes the player. Prints the board size
    and a sample player line per game so the provider side is confirmed. Costs a
    few Odds-API credits; skipped when no key is set."""
    print("\n--- prop consensus (the_odds_api_wnba) ---")
    try:
        from config.global_config import GlobalConfig
        from data_normalization.normalizers.the_odds_api import \
            TheOddsAPINormalizer
        from data_sources.the_odds_api import TheOddsAPISource
    except Exception as exc:  # noqa: BLE001
        print("  (skipped — import failed:", exc, ")")
        return
    cfg = GlobalConfig()
    if not getattr(cfg, "the_odds_api_key", ""):
        print("  (skipped — no THE_ODDS_API_KEY set)")
        return
    src = TheOddsAPISource(
        cfg, sport_key="basketball_wnba", name="the_odds_api_wnba",
        default_prop_markets=cfg.the_odds_api_wnba_player_prop_markets)
    norm = TheOddsAPINormalizer(src)
    board = norm.get_consensus_board()
    games = getattr(board, "games", []) or []
    print(f"  consensus board: {len(games)} game(s)  meta={board.meta.empty_reason}")
    quoted = 0
    for g in games[:4]:
        eid = getattr(g, "event_id", None)
        props = norm.get_player_props(
            eid, cfg.the_odds_api_wnba_player_prop_markets) if eid else []
        print(f"  {getattr(g, 'away_team', '?')} @ {getattr(g, 'home_team', '?')}"
              f": {len(props)} player-prop line(s)")
        for p in props[:3]:
            print("    ", {k: p.get(k) for k in ("player", "market_key",
                                                 "point", "prob", "pos_dec")})
        quoted += len(props)
    if quoted:
        print(f"  => {quoted} lines seen — angles for these players WILL firm "
              "(calibrated_prob set).")
    else:
        print("  => NO player-prop lines returned — angles stay early reads and "
              "are dropped at the firm deadline. That's the provider, not the "
              "engine.")


if __name__ == "__main__":
    raise SystemExit(main())
