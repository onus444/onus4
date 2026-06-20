"""Diagnostic: which MLB series (and player-prop series) does Kalshi list NOW?

The MLB niche is player-props-only, but discovery is claiming 0 prop markets.
Before changing any discovery code we need to answer, from the LIVE catalog (not
a guess): does Kalshi currently list MLB player-prop series at all, and if so
what are their EXACT series tickers (so they can be seeded into
``MLBDiscovery.SERIES_ALLOWLIST`` and parsed deterministically with no LLM)?

This script is standalone and READ-ONLY: it makes ZERO LLM calls and ZERO
database writes. It only queries Kalshi's public catalog and runs each market
through the niche's OWN parsers, so what it prints is exactly what the real
discovery path would see:

  * ``MLBDiscovery.classify_series_cheap`` — the zero-LLM allow/deny/hint verdict
    (would this series even be claimed, denied, or pushed to the LLM?).
  * ``parse_mlb_ticker`` — the team/game ticker parser (legacy game markets).
  * ``parse_known_prop`` — the deterministic prop-shape parser
    (``prop_ticker_patterns``) that classifies a known prop series with no LLM.

Usage:
    python scripts/diagnose_mlb_prop_tickers.py
    python scripts/diagnose_mlb_prop_tickers.py --markets-per-series 8
    python scripts/diagnose_mlb_prop_tickers.py --show-all-series
"""

from __future__ import annotations

import argparse
import re
import sys

# Make the repo root importable when run from anywhere.
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.global_config import GlobalConfig  # noqa: E402
from data_sources.kalshi_catalog import KalshiCatalogSource  # noqa: E402
from niches.mlb.discovery import MLBDiscovery  # noqa: E402
from niches.mlb.labels import PLAYER_PROP_TYPES  # noqa: E402
from niches.mlb.prop_ticker_patterns import (known_prop_prefixes,  # noqa: E402
                                             parse_known_prop)
from niches.mlb.ticker_parser import parse_mlb_ticker  # noqa: E402

# Team/game market types the niche NO LONGER bets (legacy clutter).
_GAME_TYPES = {"match_winner", "series_winner", "playoff", "total_runs",
               "world_series"}
# Prop-ish words in a title/subtitle when the ticker prefix is unfamiliar.
_PROP_WORDS = re.compile(
    r"strikeout|home\s*run|\bhr\b|\bhits?\b|to record|total bases|"
    r"rbi|stolen base|to hit", re.IGNORECASE)
# A subtitle that reads like a player name (two-plus capitalized words, no digit).
_NAME_LIKE = re.compile(r"^[A-Z][a-z'.-]+(?:\s+[A-Z][a-z'.-]+)+$")


def _looks_mlb(series: dict) -> bool:
    tk = (series.get("series_ticker") or "").upper()
    text = f"{series.get('title', '')} {series.get('category', '')}".lower()
    return (tk.startswith("KXMLB") or "mlb" in text
            or "baseball" in text or "major league" in text)


def _classify_market(market: dict) -> str:
    """What the niche's parsers make of one market: a prop type, a game type,
    or 'unknown'."""
    ticker = market.get("ticker") or market.get("market_id") or ""
    parsed = parse_mlb_ticker(ticker)
    mtype = parsed.get("market_type")
    if mtype in _GAME_TYPES:
        return f"GAME/TEAM ({mtype})"
    prop = parse_known_prop(market)
    if prop is not None:
        tag = prop.get("market_type")
        if prop.get("parse_incomplete"):
            return f"PROP? {tag} (deterministic, INCOMPLETE: "\
                   f"{prop.get('parse_missing')})"
        return f"PROP {tag} (deterministic)"
    # No deterministic match — is it prop-shaped by text (would need the LLM)?
    blob = f"{market.get('title', '')} {market.get('subtitle', '')}"
    sub = (market.get("subtitle") or "").strip()
    if _PROP_WORDS.search(blob) or _NAME_LIKE.match(sub):
        return "PROP-LIKE (text only — needs LLM learner)"
    return "unknown"


def _print_header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--markets-per-series", type=int, default=6,
                    help="sample markets to print per MLB series (default 6)")
    ap.add_argument("--show-all-series", action="store_true",
                    help="also list every MLB-looking series, not just summary")
    args = ap.parse_args()

    config = GlobalConfig()
    catalog = KalshiCatalogSource(config=config)
    disc = MLBDiscovery()

    _print_header("STEP 1 — fetch the Kalshi series catalog")
    try:
        series = catalog.get_all_series()
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: could not reach the Kalshi catalog: {exc}")
        print("(On a sandboxed host the public endpoint may 403; run this on "
              "the machine where `cli.py run` reports kalshi_catalog: healthy.)")
        return 1
    print(f"total series in catalog: {len(series)}")

    mlb_series = [s for s in series if _looks_mlb(s)]
    print(f"MLB-looking series: {len(mlb_series)}")
    if not mlb_series:
        print("\nNo MLB series found in the catalog at all. Either the catalog "
              "fetch is filtered/empty or Kalshi lists no MLB markets right now.")
        return 0

    # Cheap (zero-LLM) verdict for each MLB series — exactly what discovery does.
    _print_header("STEP 2 — cheap discovery verdict per MLB series "
                  "(allow / deny / hint / skip)")
    verdicts: dict[str, list] = {"match": [], "no_match": [], "hint": [],
                                 "skip": []}
    for s in mlb_series:
        cls, method, _ = disc.classify_series_cheap(s)
        bucket = cls if cls in verdicts else "skip"
        verdicts[bucket].append(s)
        if args.show_all_series:
            print(f"  [{(cls or 'skip').upper():8}] "
                  f"{s.get('series_ticker',''):22} {s.get('title','')[:46]}")
    print(f"  allowlisted (claimed, no LLM): {len(verdicts['match'])}")
    print(f"  denylisted  (skipped):         {len(verdicts['no_match'])}  "
          "<- legacy game/team series live here")
    print(f"  keyword hint (-> LLM queue):   {len(verdicts['hint'])}  "
          "<- only these reach the LLM; with no credits they never classify")
    print(f"  skipped silently:              {len(verdicts['skip'])}")

    # The real question: do any MLB series contain PLAYER-PROP markets?
    _print_header("STEP 3 — sample markets per MLB series → prop vs game shape")
    prop_series: dict[str, dict] = {}
    for s in mlb_series:
        tk = s.get("series_ticker") or ""
        try:
            markets = catalog.get_series_markets(tk)
        except Exception as exc:  # noqa: BLE001
            print(f"\n{tk}: market fetch failed: {exc}")
            continue
        if not markets:
            continue
        kinds: dict[str, int] = {}
        for m in markets:
            kind = _classify_market(m)
            head = kind.split(" ")[0]
            kinds[head] = kinds.get(head, 0) + 1
        is_prop = any(k.startswith("PROP") for k in kinds)
        print(f"\n{tk}  |  {s.get('title','')[:60]}")
        print(f"   markets: {len(markets)}  shapes: "
              + ", ".join(f"{k}×{v}" for k, v in sorted(kinds.items())))
        for m in markets[:args.markets_per_series]:
            print(f"     - {m.get('ticker',''):34} "
                  f"sub={m.get('subtitle','')[:24]!r:26} "
                  f"=> {_classify_market(m)}")
        if is_prop:
            prop_series[tk] = {
                "title": s.get("title", ""),
                "verdict": disc.classify_series_cheap(s)[0],
                "n_markets": len(markets),
                "deterministic": tk.upper() in known_prop_prefixes(),
            }

    # Cross-check: prop-shaped markets whose series ticker isn't KXMLB* at all.
    _print_header("STEP 4 — keyword sweep across ALL open markets "
                  "(catches non-KXMLB prop series)")
    try:
        for kw in ("strikeout", "home run", "to record a hit", "total hits"):
            hits = catalog.search_markets(kw)
            extra = sorted({h.get("series_ticker", "") for h in hits
                            if "MLB" in (h.get("series_ticker", "")
                                         + h.get("ticker", "")).upper()})
            print(f"  {kw!r:20} -> {len(hits)} markets; "
                  f"MLB-ish series: {extra or '—'}")
    except Exception as exc:  # noqa: BLE001
        print(f"  keyword sweep skipped: {exc}")

    # The actionable answer.
    _print_header("VERDICT — do MLB player-prop series exist right now?")
    if not prop_series:
        print("NO player-prop-shaped MLB series found in the live catalog.")
        print("=> The 0-predictions result is CORRECT for the current catalog: "
              "there is nothing to price. Re-run on a game day / closer to first "
              "pitch, when Kalshi posts player props.")
        return 0
    print(f"YES — {len(prop_series)} MLB series carry player-prop-shaped "
          "markets:\n")
    seed_ready, needs_llm = [], []
    for tk, info in sorted(prop_series.items()):
        flag = "MODELED — deterministic" if info["deterministic"] \
            else "not modeled (futures/award/leader or new shape)"
        print(f"  {tk:22} verdict={str(info['verdict']):8} "
              f"markets={info['n_markets']:<4} [{flag}]")
        (seed_ready if info["deterministic"] else needs_llm).append(tk)
    print("\nMODELED single-game player-prop series — already in "
          "SERIES_ALLOWLIST / prop_ticker_patterns (claimed with ZERO LLM):")
    print("  " + (", ".join(seed_ready) or "— none on the slate right now"))
    print("\nThe rest are prop-SHAPED but NOT modeled (season leaders, awards,"
          "\nfutures, novelty, college/cricket). They are intentionally left out"
          "\nof scope — do NOT blanket-seed them; only add a series here after a"
          "\nmodel + parser template exist for its exact stat line:")
    print("  " + (", ".join(needs_llm) or "—"))
    print("\nNOTE: a series whose verdict is 'no_match' is on the DENYLIST and "
          "will be skipped even if seeded — check niches/mlb/discovery.py "
          "SERIES_DENYLIST for it first.")
    print(f"\n(For reference, modeled prop types: {', '.join(PLAYER_PROP_TYPES)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
