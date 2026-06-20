#!/usr/bin/env python3
"""onus4 CLI.

Commands:
    scan --niche chess        one scan pass for a single niche (paper)
    run                       full loop in paper mode (default venue)
    backtest --niche cs2      quant-model walk-forward backtest, offline
    report                    calibration report from the ledger
    settle MARKET --outcome yes|no
    guardian                  print Guardian status
    reset-breaker             manually re-arm the circuit breaker
    bootstrap-chess           build the titled-player crosswalk + TT history
    health                    health-check every data source
    inspect-memory --niche X  show what memory holds for a niche
    reset-memory --niche X    wipe a niche's learned memory (scope learned|all)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from dotenv import load_dotenv


class _CentralFormatter(logging.Formatter):
    """Render log timestamps in Central time (the operator is in Dallas).
    Storage stays UTC everywhere; only the displayed stdout line is Central."""

    def formatTime(self, record, datefmt=None):
        from core.timefmt import from_epoch, to_central
        local = to_central(from_epoch(record.created))
        if datefmt:
            return local.strftime(datefmt)
        return local.strftime("%Y-%m-%d %I:%M:%S %p %Z")


def _setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_CentralFormatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    root.handlers = [handler]


def _build_orchestrator():
    from config.global_config import GlobalConfig
    from core.orchestrator import Orchestrator
    return Orchestrator(GlobalConfig())


def cmd_scan(args) -> int:
    orch = _build_orchestrator()
    if args.niche not in orch.niches:
        print(f"unknown niche {args.niche!r}; available: {list(orch.niches)}")
        return 1
    stats = orch.scan_niche(args.niche)
    print(json.dumps(stats, indent=2))
    return 0


def cmd_run(args) -> int:
    orch = _build_orchestrator()
    if orch.venue.is_live():
        print("!" * 60)
        print("! LIVE VENUE CONFIGURED — real money. Ctrl-C now if unintended.")
        print("!" * 60)
    orch.run_forever()
    return 0


def cmd_backtest(args) -> int:
    # Backtests don't need venues/guardian — build just the niche + sources.
    from config.global_config import GlobalConfig
    from data_sources import register_source
    from data_sources.chesscom import ChessComSource
    from data_sources.esports_hltv import EsportsSource
    from data_sources.lichess import LichessSource
    from niches.registry import build_niches

    register_source(LichessSource())
    register_source(ChessComSource())
    register_source(EsportsSource())
    niches = build_niches(GlobalConfig())
    if args.niche not in niches:
        print(f"unknown niche {args.niche!r}; available: {list(niches)}")
        return 1
    result = niches[args.niche].backtest(limit=args.limit)
    print(json.dumps(result, indent=2))
    return 0


def cmd_report(args) -> int:
    from config import cfg_get
    from config.global_config import GlobalConfig
    from store.calibration import full_report
    from store.ledger import Ledger

    config = GlobalConfig()
    ledger = Ledger(cfg_get(config, "ledger_path", "onus4_ledger.sqlite"))
    print(full_report(ledger, cfg_get(config, "enabled_niches", []),
                      window_days=args.days))
    return 0


def cmd_settle(args) -> int:
    orch = _build_orchestrator()
    orch.settle_market(args.market_id, args.outcome == "yes")
    print(f"settled {args.market_id} as {'YES' if args.outcome == 'yes' else 'NO'}")
    return 0


def cmd_guardian(args) -> int:
    orch = _build_orchestrator()
    print(json.dumps(orch.guardian.status(), indent=2, default=str))
    return 0


def cmd_reset_breaker(args) -> int:
    orch = _build_orchestrator()
    orch.guardian.reset_breaker()
    print("circuit breaker reset")
    return 0


def cmd_bootstrap_chess(args) -> int:
    """Build the chess data sources the bot keeps asking for: the titled-player
    name→handle crosswalk and the Titled Tuesday history backfill. Free,
    unauthenticated Chess.com API; run once (the orchestrator also runs this
    automatically on first startup)."""
    orch = _build_orchestrator()
    niche = orch.niches.get("chess")
    if niche is None:
        print("chess niche not enabled")
        return 1
    print("bootstrapping titled-player handle table "
          "(auto-resumes from cached state)...")
    result = niche.bootstrap_player_handles()
    if result.get("status") == "complete":
        orch.memory.mark_capability_added("chess_player_resolver", "chess")
    total = result.get("total_cached", orch.memory.player_handle_count())
    print(f"  player handles: {result.get('status', 'done')} — "
          f"+{result.get('added', 0)} new, {total} total cached")
    weeks = args.weeks
    print(f"backfilling the last {weeks} Titled Tuesday events...")
    n_events = niche.backfill_titled_tuesday(weeks=weeks)
    if n_events:
        orch.memory.mark_capability_added("chess_titled_tuesday", "chess")
    print(f"  stored {n_events} Titled Tuesday events")
    return 0


def _open_memory():
    from config import cfg_get
    from config.global_config import GlobalConfig
    from store.market_memory import MarketMemory
    config = GlobalConfig()
    return MarketMemory(cfg_get(config, "memory_path", "onus4_memory.sqlite"))


def cmd_inspect_memory(args) -> int:
    """Print a read-only snapshot of what the database remembers for a niche —
    per-table row counts and the strongest learned per-team/per-player ratings."""
    memory = _open_memory()
    try:
        summary = memory.maintenance.summarize_niche_memory(args.niche)
    finally:
        memory.close()
    counts = summary["counts"]
    labels = summary["labels"]
    print(f"memory for niche {args.niche!r}:")
    for table, n in counts.items():
        print(f"  {labels.get(table, table):24s} {n:6d}")
    top = summary["top_subject_ratings"]
    if top:
        print("  strongest per-subject ratings (|rating|, n settlements):")
        for r in top:
            print(f"    {r['subject']:24s} {r['market_type']:14s} "
                  f"rating={r['rating']:+.4f} n={r['n']}")
    return 0


def cmd_reset_memory(args) -> int:
    """Wipe a single niche's remembered data. ``--scope learned`` (default)
    clears the regenerable soft memory + caches; ``--scope all`` also clears the
    calibration history and series classifications. Requires --yes to proceed."""
    if not args.yes:
        print(f"This will wipe '{args.scope}' memory for niche "
              f"{args.niche!r}. Re-run with --yes to confirm.")
        return 1
    memory = _open_memory()
    try:
        deleted = memory.maintenance.reset_niche_memory(args.niche, args.scope)
    finally:
        memory.close()
    total = sum(deleted.values())
    print(f"reset '{args.scope}' memory for niche {args.niche!r} "
          f"({total} rows):")
    for table, n in deleted.items():
        print(f"  {table:28s} {n:6d}")
    return 0


def cmd_wipe_niche(args) -> int:
    """HARD wipe a niche across memory + ledger + niche-owned tables — a complete
    fresh start. Irreversible; requires --yes. For MLB this also clears the
    player and ticker-pattern stores so the niche rediscovers and re-learns from
    scratch under its current logic."""
    from config import cfg_get
    from config.global_config import GlobalConfig
    from core.niche_wipe import wipe_niche
    from store.ledger import Ledger
    if not args.yes:
        print(f"This will IRREVERSIBLY delete ALL state for niche "
              f"{args.niche!r} across the memory and ledger databases "
              f"(discovered markets, predictions, decisions, bets, outcomes, "
              f"capabilities, and any niche-owned tables). Re-run with --yes to "
              f"confirm.")
        return 1
    config = GlobalConfig()
    memory = _open_memory()
    ledger = Ledger(cfg_get(config, "ledger_path", "onus4_ledger.sqlite"))
    try:
        report = wipe_niche(memory, ledger, args.niche)
    finally:
        memory.close()
        ledger.close()
    total = 0
    print(f"hard-wiped niche {args.niche!r}:")
    for store_name, counts in report.items():
        if not counts:
            continue
        print(f"  [{store_name}]")
        for table, n in counts.items():
            total += n
            print(f"    {table:28s} {n:6d}")
    print(f"  total rows cleared: {total}")
    return 0


def cmd_health(args) -> int:
    from data_sources import all_sources, register_source
    from data_sources.chesscom import ChessComSource
    from data_sources.esports_hltv import EsportsSource
    from data_sources.kalshi_catalog import KalshiCatalogSource
    from data_sources.lichess import LichessSource
    from data_sources.odds.kalshi_odds import KalshiOddsSource
    from data_sources.odds.polymarket_odds import PolymarketOddsSource
    from data_sources.pandascore import PandaScoreSource
    from data_sources.mlb_stats_api import MLBStatsAPISource
    from data_sources.open_meteo import OpenMeteoSource
    from data_sources.espn_api import ESPNSource
    from data_sources.pybaseball_source import PyBaseballSource
    from config import cfg_get
    from config.global_config import GlobalConfig

    config = GlobalConfig()
    register_source(KalshiOddsSource(config))
    register_source(KalshiCatalogSource(config))
    register_source(PolymarketOddsSource(config))
    register_source(LichessSource())
    register_source(ChessComSource())
    register_source(EsportsSource())
    register_source(PandaScoreSource(config))
    if cfg_get(config, "enable_mlb", True):
        register_source(MLBStatsAPISource(None, config))
    if cfg_get(config, "open_meteo_enabled", True):
        register_source(OpenMeteoSource(config))
    if cfg_get(config, "espn_api_enabled", True):
        register_source(ESPNSource(config))
    if cfg_get(config, "pybaseball_enabled", True):
        register_source(PyBaseballSource(config))
    for name, source in all_sources().items():
        h = source.health_check()
        flag = "OK " if h.healthy else "DOWN"
        extra = f" ({h.detail})" if h.detail else ""
        print(f"  [{flag}] {name:18s} {h.latency_ms:7.0f}ms{extra}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    _setup_logging()
    parser = argparse.ArgumentParser(prog="onus4")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("scan", help="single niche scan (paper by default)")
    p.add_argument("--niche", required=True)
    p.set_defaults(fn=cmd_scan)

    p = sub.add_parser("run", help="full loop on the configured venue")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("backtest", help="offline quant-model backtest")
    p.add_argument("--niche", required=True)
    p.add_argument("--limit", type=int, default=200)
    p.set_defaults(fn=cmd_backtest)

    p = sub.add_parser("report", help="calibration report")
    p.add_argument("--days", type=float, default=90)
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("settle", help="record a market outcome")
    p.add_argument("market_id")
    p.add_argument("--outcome", choices=["yes", "no"], required=True)
    p.set_defaults(fn=cmd_settle)

    p = sub.add_parser("guardian", help="Guardian status")
    p.set_defaults(fn=cmd_guardian)

    p = sub.add_parser("reset-breaker", help="re-arm the circuit breaker")
    p.set_defaults(fn=cmd_reset_breaker)

    p = sub.add_parser("bootstrap-chess",
                       help="build the titled-player crosswalk + TT history")
    p.add_argument("--weeks", type=int, default=52)
    p.set_defaults(fn=cmd_bootstrap_chess)

    p = sub.add_parser("inspect-memory",
                       help="show what memory holds for a niche (read-only)")
    p.add_argument("--niche", required=True)
    p.set_defaults(fn=cmd_inspect_memory)

    p = sub.add_parser("reset-memory",
                       help="wipe a niche's learned memory")
    p.add_argument("--niche", required=True)
    p.add_argument("--scope", choices=["learned", "all"], default="learned",
                   help="'learned' = ratings/learnings/caches (default); "
                        "'all' = also calibration history + classifications")
    p.add_argument("--yes", action="store_true",
                   help="confirm the wipe (required to proceed)")
    p.set_defaults(fn=cmd_reset_memory)

    p = sub.add_parser("wipe-niche",
                       help="HARD wipe ALL of a niche's state (memory + ledger; "
                            "irreversible)")
    p.add_argument("--niche", required=True)
    p.add_argument("--yes", action="store_true",
                   help="confirm the irreversible full wipe (required)")
    p.set_defaults(fn=cmd_wipe_niche)

    p = sub.add_parser("health", help="data source health checks")
    p.set_defaults(fn=cmd_health)

    args = parser.parse_args(argv)

    # Only the long-running 'run' command needs the lock. One-shot commands
    # (scan, backtest, report, settle, health, etc.) can run alongside it.
    needs_lock = getattr(args, "fn", None) is cmd_run
    if needs_lock:
        from core.process_lock import acquire, release
        acquire()
        try:
            return args.fn(args)
        finally:
            release()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
