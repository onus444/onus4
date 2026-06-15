# onus4

A modular prediction-market intelligence system. Niche-specific quant models
produce calibrated probabilities; a bounded AI orchestrator researches what
the models can't see; a fee-aware edge engine decides whether anything is
actually worth betting; Guardian makes sure nothing dangerous ever happens;
and a ledger keeps the system honest about whether it has edge.

**Paper-first.** The system runs end-to-end with zero real capital at risk by
default. Live trading exists, is fully implemented, and is hard-gated off
(see [Going Live](#going-live)).

---

## Design truths (the non-negotiables)

1. **The quant models are the spine; the AI is an orchestrator.** LLMs are
   not calibrated probability estimators. Per-niche models
   (Glicko-logistic for chess, recency-weighted Elo for CS2) produce the
   probabilities and are backtestable. The AI layer
   (`engine/ai_orchestrator.py`) researches breaking information through the
   data-source registry, then may *nudge* a probability within a configured
   band (`ai_max_abs_adjustment`, clamped in code regardless of what the
   model returns) or veto a bet. Every intervention is logged with both the
   requested and applied probability, so calibration can tell you whether the
   AI is net-positive — and you can dial its authority down if it isn't.

2. **Fees are priced in explicitly; near-50¢ taker trades are refused.**
   Kalshi taker fees are `0.07·P·(1−P)` per contract (peaking at 50¢, where a
   taker needs ~51.75% just to break even). The edge engine
   (`edge/edge_engine.py`) computes EV net of real fees, prefers maker
   orders, refuses taker orders inside the configurable coinflip band
   outright, and emits a bet intent only when net edge clears the cushion.
   Refusals are logged with reasons — they're data too.

3. **Kalshi is the write venue; Polymarket is read-only.** As of mid-2026
   Polymarket has no US programmatic write access. `venues/polymarket.py`
   reads odds for cross-checking and raises a clear error on writes; when
   access changes, implementing its write methods is the only edit needed.

4. **`getattr` for all config reads.** Every config access goes through
   `cfg_get(cfg, "name", default)` (`config/__init__.py`). Deprecating a
   config field can never crash the system with an `AttributeError`.

## Architecture

```
core/orchestrator.py        the main loop (wiring only, no logic)
  │
  ├─ niches/                Layer 1 — plugins: chess/, cs2/
  │    └─ niche.py, model.py, features.py, config.py   per niche
  ├─ data_sources/          Layer 2 — dumb pipes w/ cache + rate limits
  │    ├─ lichess.py, chesscom.py, esports_hltv.py, pandascore.py
  │    ├─ mlb_stats_api.py, open_meteo.py, espn_api.py, pybaseball_source.py
  │    ├─ kalshi_catalog.py  series/event/market catalog (discovery feed)
  │    └─ odds/kalshi_odds.py, odds/polymarket_odds.py
  ├─ discovery/             Layer 2.5 — autonomous market discovery
  │    ├─ market_discovery.py   DiscoveredMarket + NicheDiscovery ABC
  │    └─ niche_market_matcher.py  one-batch LLM fuzzy matcher
  ├─ engine/                Layer 3 — prediction
  │    ├─ prediction.py     Prediction + AIAdjustment provenance objects
  │    ├─ quant.py          runs niche models, applies recalibration
  │    └─ ai_orchestrator.py  bounded AI layer (Anthropic API)
  ├─ edge/                  Layer 4 — fees.py, edge_engine.py, sizing.py
  ├─ venues/                Layer 5 — paper.py (default), kalshi.py, polymarket.py
  ├─ store/                 Layer 6 — ledger.py, calibration.py, feedback.py,
  │                                   market_memory.py (the intelligence layer)
  └─ core/                  Layer 7 — guardian.py, scheduler.py, orchestrator.py,
                                      settlement_poller.py
reporting/discord_reporter.py   optional webhook embeds (off unless configured)
cli.py                          entry point
```

The loop, per niche, per scan: **discovered markets → quant predict (with
memory-learned priors) → AI orchestrate → edge evaluate → Guardian approve →
execute → ledger + memory → (every 15 min) settlement poll → learning
extraction → (daily) feedback/recalibration.**

Discovery runs on startup and every `discovery_interval_scans` scans: the
Kalshi catalog is swept, each niche's `NicheDiscovery` claims its markets
(series-ticker → category → one-batch LLM fuzzy match, cheapest first), and
claimed markets land in `MarketMemory`. The scan then prices exactly those
tickers — no more blind `match_market` pattern guessing. Settled outcomes are
auto-polled, fed back into memory, and distilled into structured *learnings*
(player strength vs market, per-tournament model bias) that sharpen the next
scan's prior before the AI ever sees it.

## Setup

```bash
git clone <repo> && cd onus4
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in what you have; empty is fine for paper
pytest                       # 76 tests, all offline
```

Python ≥ 3.10. With an empty `.env` the system runs paper mode on quant
models alone (the AI layer degrades gracefully without `ANTHROPIC_API_KEY`;
set it to enable the orchestrator).

### Data source attribution

All enrichment feeds are free and keyless. Per their terms:

- **Weather data by [Open-Meteo.com](https://open-meteo.com)**, licensed
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **ESPN** — undocumented public endpoints, used read-only and degraded
  gracefully on schema drift.
- **[pybaseball](https://github.com/jldbc/pybaseball)** wraps FanGraphs,
  Baseball-Reference, and Baseball Savant (Statcast). Install pulls in pandas /
  beautifulsoup4 / lxml; the first call to many functions is slow, so this
  source caches to disk under `.cache/pybaseball/`.

## Usage

```bash
python cli.py health                    # data source health checks
python cli.py backtest --niche chess    # offline model calibration check
python cli.py backtest --niche cs2
python cli.py scan --niche chess        # one paper scan pass
python cli.py run                       # full paper loop (Ctrl-C to stop)
python cli.py report                    # calibration report from the ledger
python cli.py settle KXCHESS-... --outcome yes   # record a resolution
python cli.py guardian                  # Guardian status
python cli.py reset-breaker             # deliberate re-arm after a trip
```

Touching the kill-switch file (default `.kill_switch`, see
`ONUS4_KILL_SWITCH`) halts all betting — paper included — until removed.

## Safety model (Guardian)

Every bet intent passes `core/guardian.py`, which fails closed:

| Gate | Behavior |
|---|---|
| Kill switch | file exists → halt everything |
| Live gate | real venues need `config.live_trading_enabled` **AND** `LIVE_TRADING=true` env |
| Stale data | prediction inputs older than `max_data_age_seconds` → deny |
| AI veto | bounded veto authority, logged |
| Loss caps | daily/weekly realized-loss caps; **circuit breaker latches at 80%** of a cap and stays latched until `reset-breaker` |
| Exposure | per-market, per-niche, and total $ caps |

The Kalshi venue *independently* re-checks the live gate on every write
(`venues/kalshi.py`), so an orchestrator bug cannot place a real order
through a closed gate.

## Going Live

Flipping to real money is deliberately a three-step act, and each step is
loud:

1. Put Kalshi credentials in `.env` (`KALSHI_API_KEY_ID`,
   `KALSHI_PRIVATE_KEY_PATH` — RSA key from the Kalshi dashboard).
2. Edit `config/global_config.py`: `live_trading_enabled = True` **and**
   `default_venue = "kalshi"`.
3. Set `LIVE_TRADING=true` in the environment.

Any one missing → `LiveTradingDisabled` / Guardian denial. Before doing any
of this, run paper long enough for `python cli.py report` to show positive
realized P&L and sane calibration over a real sample. The report tells you
the truth; believe it.

## Calibration & feedback

`store/calibration.py` reports Brier score, log loss, calibration buckets,
ROI, and predicted-vs-realized edge — per niche, and separately for the raw
quant probability vs the AI-adjusted final probability (with helped/hurt
counts per AI intervention). `store/feedback.py` runs daily: it fits a
Platt-scaling recalibration per niche (only applied when it demonstrably
improves in-sample log loss on ≥30 settled predictions) and health-checks
every data source, flagging the unreliable ones in the ledger.

## Dashboard

A local web dashboard provides full visibility into onus4's predictions,
memory, calibration, and AI activity. It runs as a separate process and
reads from the same SQLite databases the bot uses.

### Starting

In a second terminal, with the venv active:

    python -m dashboard

Then open http://127.0.0.1:8080 in your browser.

The dashboard runs alongside `python cli.py run` safely — SQLite is in WAL
mode so concurrent reads and writes don't block each other. The dashboard
opens the memory and ledger files **read-only** (`mode=ro`); the only table it
ever writes to is `dashboard_commands`, which the orchestrator polls and applies
on its own 10-second schedule.

### What you can do from the dashboard

- See live status of every niche and every prediction
- Drill into a single market's full history, AI reasoning, and confidence
- Watch calibration curves descend as the bot learns
- Audit the bot's track record by niche, model, and subject
- Pause, resume, and configure the bot without restarting it
- Trigger re-evaluation when new data sources come online

### How control works (write-back, not direct mutation)

A control click does not touch orchestrator state. It inserts a row into
`dashboard_commands` (`pending`); the orchestrator's `_poll_dashboard_commands`
job validates it against a small allow-list of handlers
(`core/dashboard_commands.py`), applies it via existing public methods, and marks
it `applied` / `failed` / `rejected` with a message. This survives restarts, is
auditable, and can never put the bot in an undefined state. Applied commands
appear in the home activity ticker.

### Configuration

| Env var | Default | Purpose |
| ------- | ------- | ------- |
| ONUS4_DASHBOARD_HOST | 127.0.0.1 | Bind address (localhost-only by default) |
| ONUS4_DASHBOARD_PORT | 8080 | HTTP port |
| ONUS4_DASHBOARD_REQUIRE_AUTH | false | (Future) require token auth |
| DASHBOARD_TOKEN | (empty) | (Future) token for auth |
| ONUS4_MEMORY / ONUS4_LEDGER | (bot defaults) | Which SQLite files to read |

### Auth (localhost-only today, deployment-ready)

The initial release binds to `127.0.0.1` and trusts the loopback — no auth.
The seam is already in place (`dashboard/dashboard_auth.py`, `current_user`):
flipping `ONUS4_DASHBOARD_REQUIRE_AUTH=true` and setting `DASHBOARD_TOKEN`, then
filling in the marked ~10-line token check and binding to `0.0.0.0`, is all a
future hosted deployment (Railway, Fly.io) needs. No architectural change.

### Architecture (SRP)

`dashboard/` is a self-contained top-level package that depends only on
`store/` and `core.timefmt`. It imports nothing from `engine/`, `discovery/`,
or `niches/`, and contains no prediction/edge/calibration math — the read layer
(`dashboard/data/`) runs focused SQL and reuses `store.calibration`'s Brier /
log-loss primitives, and the routes render results. It could be lifted into its
own repository with just those two dependencies.

## Extending

**New niche** — create `niches/<name>/` implementing the `Niche` ABC
(`match_market`, `predict`, `backtest`), add it to the dict in
`niches/registry.py`, and list it in `enabled_niches`. To make it
self-discover Kalshi markets, also add a `NicheDiscovery` implementation
(`discovery/market_discovery.py` ABC: `claim_markets`, `extract_metadata`)
and one entry in `build_discoveries`. Add its webhook env var
(`DISCORD_WEBHOOK_<NAME>`) and any data source(s). No edits to catalog,
memory, matcher, or the settlement poller.

**New data source** — subclass `DataSource` (`fetch`, `normalize`,
`health_check`; cache + rate limiting are inherited), register it in
`core/orchestrator.py`. Write `description` for the AI orchestrator — that
text is how it discovers and queries your source dynamically.

**New venue** — implement the `Venue` ABC (`venues/base.py`). Return
YES-side prices in `[0,1]`; add a `FeeSchedule` in `edge/fees.py` (unknown
venues default to worst-case Kalshi fees on purpose).

## Builder's notes (deviations from the spec, with reasons)

- **Market/Order/Fill types live in `venues/base.py`**, not a separate
  models module — they're the venue layer's language, and keeping them next
  to the `Venue` ABC makes the plugin boundary self-describing.
- **`reporting/` not `discord/`** — a top-level `discord` package would
  shadow discord.py. The reporter uses a plain webhook (no gateway, no event
  loop, one less dependency) and is disabled unless `DISCORD_WEBHOOK_URL` is set.
- **Own ~60-line scheduler** instead of APScheduler — the need is exactly
  "interval jobs that can't kill the loop"; swap it out behind the same
  three methods if cron schedules become necessary.
- **CS2 source is generic, not an HLTV scraper** — HLTV has no official
  API and scrapes are brittle. Point `ONUS4_CS2_API_URL` at any JSON
  match-history backend; without it, a bundled sample dataset keeps the
  niche fully exercisable offline (and its health check honestly reports
  "degraded" so sample data can't masquerade as a live feed).
- **The AI orchestrator's final answer goes through a structured-output
  call** (JSON schema enforced server-side) after its tool-use research
  loop, so parsing can't fail silently; its data budget
  (`ai_max_data_requests`) is enforced in the loop, and probability bounds
  are clamped in code (`tests/test_ai_bounds.py` proves it).
- **Paper maker fills are deliberately pessimistic** (base fill probability
  plus an adverse-selection boost when the market trades through you), so
  paper results understate rather than flatter edge.

### Sprint 3 (discovery + memory) notes

- **Discovery is its own layer (`discovery/`)**, sitting between the catalog
  source and the niches. `KalshiCatalogSource` knows the catalog and nothing
  else; `NicheDiscovery` subclasses own the claiming logic. Adding a niche's
  discovery is one line in `build_discoveries` — zero edits to catalog, memory,
  or matcher, matching the "new niche = new folder + registry entry" rule.
- **Series-ticker seeds are best-effort; the LLM pass is the safety net.** The
  seeded chess/cs2 series tickers are inferred from Kalshi URL patterns and
  may be wrong. Discovery runs cheapest-first (series → category → LLM batch),
  so wrong seeds cost nothing and the one-batch LLM match (confidence ≥ 0.85)
  finds the real markets. With no API key the LLM pass is skipped and discovery
  falls back to regex/keyword claiming — the system still discovers, just less.
- **Memory learnings are applied in the niche, not inside the pure model.**
  The spec says "`model.py` applies learnings"; we keep `win_probability`
  deterministic and backtestable by giving it an optional `calibration_shift`
  (default 0.0, so the offline backtest is untouched) and computing that shift
  in `ChessNiche` from `MarketMemory`. Same outcome — the quant number the AI
  sees is already memory-corrected — without a DB handle in the model or a
  contaminated backtest. The shift is bounded by `ai_max_abs_adjustment`.
- **PandaScore is the canonical CS2 feed, with graceful fallback.** It
  registers as `pandascore` and the cs2 niche prefers it, falling back to
  the bundled sample feed when `PANDASCORE_API_KEY` is unset (health check
  reports the degradation honestly). HLTV scraping was rejected for the same
  ToS/brittleness reasons as Sprint 1.
- **The settlement poller takes a `catalog` + optional `venue`.** The spec's
  signature named a `kalshi_odds` argument; per-market settlement status lives
  most naturally on the catalog source (`get_market_status`), and an optional
  `venue` lets the poller reconcile paper cash while still recording outcomes,
  memory settlement, and learning extraction in one place.
