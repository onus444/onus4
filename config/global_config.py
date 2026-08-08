"""Global system configuration.

Plain attribute-bag classes, deliberately not pydantic models: fields here get
added, deprecated, and commented out over time, and consumers must survive
that. Consumers read via ``cfg_get(cfg, "field", default)`` so a missing field
degrades to a sane default instead of crashing.

Environment variables override file/class defaults where noted. Secrets
(API keys) live ONLY in the environment, never here.
"""

import os


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class GlobalConfig:
    """Top-level system config. Instantiate once and pass down; components
    must not import a global singleton so tests can inject their own."""

    def __init__(self) -> None:
        # ------------------------------------------------------------------
        # Safety / Guardian — the most important block in the file.
        # ------------------------------------------------------------------
        # LIVE trading is DOUBLE-gated: this flag AND the LIVE_TRADING env var
        # must both be true. Default is paper. Flipping this is a deliberate,
        # documented act (see README "Going Live").
        self.live_trading_enabled = False
        # Path watched by Guardian; touch this file to halt everything.
        self.kill_switch_file = os.environ.get("ONUS4_KILL_SWITCH", ".kill_switch")
        # Hard loss caps (USD, realized + unrealized on settled bets).
        self.max_daily_loss = _env_float("ONUS4_MAX_DAILY_LOSS", 50.0)
        self.max_weekly_loss = _env_float("ONUS4_MAX_WEEKLY_LOSS", 150.0)
        # Circuit breaker: halt NEW bets at this fraction of the loss cap
        # (mirrors the SOY BOYS 80% pattern). Existing orders may be managed.
        self.circuit_breaker_fraction = 0.8
        # Exposure limits (USD at risk).
        self.max_exposure_per_market = 25.0
        self.max_exposure_per_niche = 100.0
        self.max_total_exposure = 250.0
        # Halt a niche if its freshest data is older than this (seconds).
        self.max_data_age_seconds = 6 * 3600

        # ------------------------------------------------------------------
        # Bankroll / sizing
        # ------------------------------------------------------------------
        self.paper_starting_balance = 1000.0
        self.kelly_fraction = 0.25          # fractional Kelly multiplier
        self.max_bet_fraction = 0.02        # hard cap: fraction of bankroll per bet
        self.min_bet_usd = 1.0              # don't bother below this

        # ------------------------------------------------------------------
        # Edge engine
        # ------------------------------------------------------------------
        # Required edge AFTER fees and half-spread, in probability points.
        self.edge_cushion = 0.02
        # Contested-coinflip guard: inside this price band, taker orders are
        # refused outright (fees peak at 50c; see fees.py) and maker orders
        # need extra cushion.
        self.coinflip_band_low = 0.40
        self.coinflip_band_high = 0.60
        self.coinflip_extra_cushion = 0.02
        # Refuse markets whose spread exceeds this many cents — too illiquid
        # to trust the mid, too costly to cross.
        self.max_spread = 0.10
        # Prefer resting maker orders; takers only when edge is large.
        self.prefer_maker = True
        self.taker_min_extra_edge = 0.02    # extra edge required to cross the spread

        # ------------------------------------------------------------------
        # AI orchestrator (bounded authority — see engine/ai_orchestrator.py)
        # ------------------------------------------------------------------
        self.ai_enabled = True
        self.ai_model = os.environ.get("ONUS4_AI_MODEL", "claude-opus-4-8")
        # Sprint 16 model tiering. Each logical AI role maps to a tier
        # (fast/balanced/deep); each tier resolves to a concrete slug. Defaults
        # and resolution live in config/model_policy.py — the high-volume jobs
        # run on cheaper tiers (Sonnet/Haiku) while the auditor stays deep. All
        # overridable via env (ONUS4_MODEL_FAST/BALANCED/DEEP, ONUS4_MODEL_<ROLE>)
        # or these dicts. Empty = use model_policy defaults derived from ai_model.
        self.model_tiers: dict = {}            # tier -> explicit slug override
        self.model_roles: dict = {}            # role -> tier override
        self.model_role_overrides: dict = {}   # role -> explicit slug override
        # Per-tier per-call cost estimate (USD) for the budget guard. Accumulated
        # PER model invocation inside a tool loop (a research pass makes several),
        # so these reflect a single cached-prompt call. The old balanced=0.01
        # under-counted a multi-tool research pass ~10x, so the daily soft cap
        # never tripped during a runaway burn. Raised to honest figures; tune from
        # real invoice numbers.
        self.llm_est_cost_usd_by_tier = {"fast": 0.005, "balanced": 0.04,
                                         "deep": 0.12}
        # The AI may move a quant probability by at most this much, clamped
        # in code regardless of what the model returns.
        self.ai_max_abs_adjustment = 0.08
        self.ai_allow_veto = True
        # Max dynamic data-source calls the AI may request per prediction. In the
        # quant-first design the deterministic enrichment (pitcher splits, weather,
        # lineup, matchup) is computed by the quant and handed to the AI, so the AI
        # acts as a light veto/sanity-check rather than a from-scratch researcher
        # and needs only a few targeted lookups. Lowered from 7 to bound per-market
        # cost; raise via config if a niche genuinely needs deeper AI research.
        self.ai_max_data_requests = 4
        self.ai_max_tokens = 2000

        # ------------------------------------------------------------------
        # LLM rate-limit / budget (Sprint 4 — the credit-burn guard).
        # ------------------------------------------------------------------
        # Hard ceilings shared across discovery classification AND the per-
        # prediction AI orchestrator. When a cap is hit the system degrades
        # gracefully (quant-only predictions, keyword-only discovery) and posts
        # a single WARN to the system channel rather than burning credits.
        self.llm_max_calls_per_scan_cycle = 20    # safety net per scan cycle
        # The startup ritual front-loads decisions across EVERY enabled niche in
        # one burst before the first scan cycle, so it gets its own, larger per-
        # cycle allowance (the daily call/dollar caps below still apply). Without
        # this it shared the steady-state cycle cap and starved later niches —
        # the first niche's markets exhausted the budget and the rest (MLB) got
        # neither a quant baseline nor an AI fallback. See LLMBudget.
        self.llm_startup_budget_calls = 60
        self.llm_max_calls_per_day = 500
        self.llm_daily_budget_usd = 5.00          # soft cap: warn 80%, halt 100%
        # Rough per-call cost estimate (USD) used for the soft budget. Tuned to
        # a small-batch Opus call; exact spend is reconciled by the provider.
        self.llm_est_cost_per_call_usd = 0.01

        # ------------------------------------------------------------------
        # Venues
        # ------------------------------------------------------------------
        self.default_venue = "paper"
        self.kalshi_api_base = os.environ.get(
            "KALSHI_API_URL", "https://api.elections.kalshi.com/trade-api/v2"
        )
        self.polymarket_gamma_base = os.environ.get(
            "POLYMARKET_API_URL", "https://gamma-api.polymarket.com"
        )

        # ------------------------------------------------------------------
        # Paper venue fill model
        # ------------------------------------------------------------------
        # Probability a resting maker order at the touch fills per simulation
        # tick. Deliberately pessimistic: real maker fills carry adverse
        # selection, so paper results should under- not over-state edge.
        self.paper_maker_fill_prob = 0.35
        self.paper_maker_adverse_selection = 0.5  # extra fill prob when price moves against us

        # ------------------------------------------------------------------
        # Store / scheduler / reporting
        # ------------------------------------------------------------------
        self.ledger_path = os.environ.get("ONUS4_LEDGER", "onus4_ledger.sqlite")
        self.scan_interval_seconds = 300
        self.feedback_interval_seconds = 24 * 3600

        # ------------------------------------------------------------------
        # Discord — per-niche channels
        # ------------------------------------------------------------------
        # System channel: Guardian alerts, hourly pulse, errors, AI
        # human-action suggestions. Legacy DISCORD_WEBHOOK_URL still works as
        # the system webhook when the new var is unset.
        self.discord_system_webhook = (
            os.environ.get("DISCORD_SYSTEM_WEBHOOK", "")
            or os.environ.get("DISCORD_WEBHOOK_URL", "")
        )
        # Per-niche webhooks from DISCORD_WEBHOOK_{NICHE_UPPER}; a niche
        # without its own webhook falls back to the system channel with a
        # niche label (the reporter never silently drops a message).
        self.discord_niche_webhooks = self._load_niche_webhooks()
        self.discord_enabled = bool(self.discord_system_webhook
                                    or self.discord_niche_webhooks)
        self.discord_queue_max_size = 50    # per-webhook message queue bound
        # Minimum spacing between consecutive webhook sends (seconds). Keeps a
        # full marketing thread (opener + a dozen replies in one scan) under
        # Discord's short-term per-webhook burst limit so no message is 429'd
        # and dropped.
        self.discord_min_send_interval_seconds = 0.6
        # System messages (pulse, startup ritual, daily summary, guardian) need
        # a SYSTEM webhook. Historically, with none set, they fell back to the
        # first niche webhook — which dumped system chatter into a niche channel.
        # Off by default now: without DISCORD_SYSTEM_WEBHOOK they log-and-drop
        # rather than pollute a niche (e.g. the marketing-only MLB channel).
        self.discord_system_fallback_to_niche = False

        # --------------------------------------------------------------
        # Discord emit gates (Sprint 8 follow-up) — QUIET by default now that
        # the dashboard at localhost:8080 owns the live prediction view.
        # Discord is a sparse push channel for events that genuinely deserve a
        # notification; the firehose (per-prediction cards, discovery /
        # prioritization summaries, data wishlists, hourly rollups) goes to the
        # dashboard instead. Flip any of these True (e.g. in a config file) to
        # restore the old noisy behavior for debugging — nothing is deleted,
        # only gated. The reporter reads each via cfg_get with these defaults.
        # --------------------------------------------------------------
        self.discord_emit_predictions = True     # curated per-niche prediction cards
        self.discord_emit_discovery = False      # discovery summary embeds
        self.discord_emit_prioritization = False  # prioritization-complete embeds
        self.discord_emit_data_wishlist = False  # AI data-wishlist asks
        self.discord_emit_pulse = True           # 5-min hero status snapshot
        self.discord_emit_capability = True      # "new capability online"
        self.discord_emit_bets = True            # bets placed + fills
        self.discord_emit_settlements = True     # market settlements
        self.discord_emit_guardian = True        # circuit breaker / kill switch
        self.discord_emit_errors = True          # errors needing human attention
        self.discord_emit_daily_summary = True   # once-per-day digest at midnight CT
        # Curated prediction cards: only post when direction flips or prob moves
        # by at least this much since the last Discord post for that market.
        self.discord_prediction_min_delta = 0.05

        # ------------------------------------------------------------------
        # Reporting behavior
        # ------------------------------------------------------------------
        self.report_all_predictions = True  # embed for EVERY prediction, not just bets
        # Per-scan summary is noisy (fires every scan). Off by default now that
        # Discord is curated to prediction + settlement cards only.
        self.report_scan_summary = False
        self.report_per_scan_summary = False  # orchestrator emits per-scan card?
        self.report_hourly_rollup = True      # once-per-hour rollup of recent scans
        # A data-wishlist suggestion for the same (niche, what) won't repost
        # more than once per this many seconds.
        self.data_wishlist_dedup_seconds = 24 * 3600

        # ------------------------------------------------------------------
        # Chess data
        # ------------------------------------------------------------------
        self.lichess_api_token = os.environ.get("LICHESS_API_TOKEN", "")
        self.chess_scan_lookahead_hours = 48   # how far ahead to look for matches
        self.chess_min_player_games = 10       # minimum games to trust a rating
        # Sprint 7: the bot builds its own chess data sources on first run.
        # Titled-player handle crosswalk (name→handle, ~3000 free API calls)
        # and Titled Tuesday history backfill. Both are one-time and idempotent.
        self.chess_bootstrap_on_startup = True
        self.chess_tt_backfill_on_startup = True
        self.chess_tt_backfill_weeks = 52
        # Days before retrying a chess name that previously failed to resolve.
        self.player_resolver_negative_ttl_days = 7

        # ------------------------------------------------------------------
        # Discovery (Sprint 3) — autonomous Kalshi market discovery
        # ------------------------------------------------------------------
        self.discovery_interval_scans = 6        # run discovery every N scans
        self.discovery_cache_ttl_seconds = 1800  # 30-min catalog cache
        self.llm_match_confidence_threshold = 0.85
        # Series per LLM classification batch. Kept well under the point where the
        # forced tool_use output (one {ticker,is_match,confidence,reasoning} per
        # series, ~40 tokens each) would exceed ai_max_tokens (2000) and truncate
        # to an empty/partial result — the cause of "classified 0/N series".
        self.llm_match_max_markets_per_batch = 25
        # When discovery claims nothing for a niche (e.g. catalog fetch failed),
        # fall back to the legacy match_market() pass so the niche isn't blind.
        self.discovery_fallback_to_match = True

        # ------------------------------------------------------------------
        # Kalshi market pipeline — the master switch for the venue layer.
        # ------------------------------------------------------------------
        # The system's product is the per-game, per-player back/fade thesis
        # cards: pure-quant predictions produced by each niche's notification
        # hook (due_notifications -> thesis card) and settled by settle_due_
        # theses. That path uses NO AI and needs no venue.
        #
        # This flag governs the SEPARATE Kalshi pipeline: autonomous market
        # discovery (the LLM series classifier + prop-ticker learner), the top-N
        # prioritized prediction loop, the per-prediction AI orchestrator, and
        # edge/venue (paper) betting — plus the "where to bet it on Kalshi" bonus
        # link folded onto each thesis card. OFF by default: operators take the
        # theses and bet wherever they want. No code is removed — flip this True
        # (or set ONUS4_KALSHI_PIPELINE_ENABLED=true) to restore the full
        # discover -> predict -> AI -> bet loop and the Kalshi links.
        self.kalshi_pipeline_enabled = _env_bool(
            "ONUS4_KALSHI_PIPELINE_ENABLED", False)

        # ------------------------------------------------------------------
        # CS2 data (PandaScore — canonical live feed)
        # ------------------------------------------------------------------
        self.pandascore_api_key = os.environ.get("PANDASCORE_API_KEY", "")
        self.pandascore_api_base = os.environ.get(
            "PANDASCORE_API_URL", "https://api.pandascore.co")

        # ------------------------------------------------------------------
        # MLB data (Sprint 13 — MLB Stats API, free + official, no key)
        # ------------------------------------------------------------------
        self.enable_mlb = True
        # Schedule cache TTL (intra-day games go final) and the longer TTL for
        # team/pitcher season stats (they barely move game-to-game).
        self.mlb_stats_api_cache_seconds = 300
        self.mlb_team_stats_refresh_seconds = 3600   # team stats once per hour
        # League FIP constant used to scale FIP (computed from MLB Stats API
        # components) onto the ERA scale. Drifts slightly year to year (~3.1-3.2);
        # update annually. Keeps the starting-pitcher signal off FanGraphs.
        self.mlb_fip_constant = 3.10
        self.discord_webhook_mlb = os.environ.get("DISCORD_WEBHOOK_MLB", "")
        # How hard to anchor the sabermetric quant toward the (sharp) bookmaker
        # consensus from The Odds API when it's available. A modest shrinkage:
        # consensus is a strong prior, but the disagreement between our model and
        # the book is part of the edge signal, so we blend rather than defer. 0.0
        # disables blending entirely (quant stands alone).
        self.mlb_consensus_blend_weight = 0.40
        # Player-prop day-of focus: only price props inside this many hours of
        # first pitch (and while live), so the full pipeline runs near game time.
        # Kept wide enough that props are priced and ranked before the delivery.
        self.mlb_pregame_window_hours = 3.0
        # When the props-ready card (the full shortlist + betting instructions)
        # is delivered, in minutes before first pitch. One game at a time, as each
        # approaches. Lineups are reliably posted by ~1h out.
        self.mlb_game_alert_lead_minutes = 60
        # Last-call threshold: once a coming-up game is within this many minutes
        # of first pitch and still has no angles, stop waiting on lineups/data and
        # commit a definitive verdict (deliver best-effort angles, or a clear "no
        # angles" with the reason). Above it, an empty build stays pending and is
        # retried each scan — the system keeps genuinely trying rather than
        # declaring no-angles prematurely.
        self.mlb_thesis_final_attempt_minutes = 20
        # Tighter threshold for FREEZING angles into the immutable output_feed: a
        # game's angles are only published to the public contract once lineups are
        # confirmed (best data) OR first pitch is within this many minutes (they
        # never posted — best-effort is the final answer). Between the last-call
        # threshold above and this one, a starters-only build still shows on the
        # dashboard but is re-attempted each scan for the lineup upgrade, so thin
        # pre-lineup angles don't get frozen into the feed they can't be replaced
        # in. This is the structural fix for 'angles built on thin enrichment'.
        self.mlb_thesis_final_publish_minutes = 5
        # How early a lineup-INDEPENDENT angle (a pitcher-strikeout call, built
        # entirely from the confirmed probable starter) may publish as a
        # PRELIMINARY call — the SAME good data, shown earlier and honestly
        # labelled. It matures in place to the final call under the same angle_id
        # once lineups confirm. Wider than the 60-min alert lead so the day's
        # pitcher angles are live hours ahead; batter props stay lineup-gated and
        # only appear at the final call. Set equal to the alert lead to disable
        # the early publish (everything then behaves exactly as before).
        self.mlb_thesis_preliminary_lead_minutes = 240
        # --- Marketing packs (Parlay Bakery X content to Discord) -------------
        # Once/day the system posts a batch of copy-paste-ready X posts for the
        # picks it's most sure of (weighted toward bet TYPES it's proven good at),
        # spread across games, each with a Gemini image prompt; that night the
        # posted picks' outcomes come back as receipts. Read-only over the
        # published angles + track record; a no-op when no MLB webhook is set.
        self.mlb_marketing_enabled = True
        # Repurpose the MLB Discord channel to marketing ONLY: suppress the
        # operational game alerts (slate preview, props-ready, now-live) so the
        # channel carries just the marketing batch + receipts. Flip False to get
        # the operational alerts back alongside.
        self.mlb_discord_marketing_only = True
        self.mlb_marketing_send_hour_ct = 11     # earliest the picks batch may fire
        # WNBA opts INTO pulling that check earlier — never later — than the
        # fixed hour above, when today's slate (niches/mlb/marketing/pack.py:
        # _send_hour_ct) tips off sooner than (fixed hour - this many hours).
        # MLB does not set this key, so it keeps the fixed hour exactly, always
        # — a sport only gets the dynamic pull by explicitly setting its own
        # ``{sport}_marketing_lead_hours``. A later NBA copy: one more line here.
        self.wnba_marketing_lead_hours = 3.0
        # The batch fires once angles across at least this many games have
        # published (a real spread, not a lone one-game post) — so it comes as
        # soon as it's genuinely a batch. A late-afternoon deadline releases
        # whatever exists on a thin/late slate so it never gets stuck.
        self.mlb_marketing_min_games = 2
        self.mlb_marketing_deadline_hour = 17
        self.mlb_marketing_batch_size = 3        # only the cream — a few top legs
        self.mlb_marketing_per_game_cap = 4      # spread across games, not one
        self.mlb_marketing_per_type_cap = 4      # spread across bet TYPES, not 12 HRs
        self.mlb_marketing_min_confidence = 0.55  # only market ones we're sure of
        # Market both PRIME and SOLID angles (everything but a ``pass`` — a
        # proven-negative / -EV side). Prime (honest, post-shrink +EV on a side
        # whose record isn't against it) still leads the thread; solid real leans
        # ride along so the channel isn't bare on thin days. Flip to True to show
        # ONLY the cream (prime) and let the channel go quiet otherwise.
        self.mlb_marketing_prime_only = False
        # Receipts post as ONE ordered batch once every posted pick has settled;
        # this CT hour is the fallback so a postponed game can't hold them forever.
        self.mlb_marketing_receipts_cutoff_hour = 23
        # Niches whose Discord channel is MARKETING-ONLY: the reporter drops any
        # non-marketing message aimed at them, so nothing but the marketing packs
        # can reach that channel (belt-and-suspenders over the niche-level gate).
        self.discord_marketing_only_niches = (
            ["mlb", "wnba"] if self.mlb_discord_marketing_only else [])
        self.mlb_require_slate_game = True
        self.mlb_only_actionable_games = True
        # Confirmed lineups / officials cache (short — moves near first pitch).
        self.mlb_lineup_cache_seconds = 120
        # Rolling-form windows for prop quant (game-log slices).
        self.mlb_batter_rolling_games = 15
        self.mlb_pitcher_rolling_starts = 5
        self.mlb_rolling_blend_weight = 0.35   # weight on rolling vs season rate
        # Game-time re-price: when lineup/scratch/weather/umpire fingerprint
        # changes materially, followed props for that game get re-predicted.
        self.mlb_game_signal_reprice_enabled = True
        # In-game (live) re-price: fold inning / starter pitch-count bucket /
        # pitching-change / score into the re-price fingerprint while a game is
        # LIVE (high ROI for K-overs — a quick hook kills further strikeouts).
        self.mlb_live_reprice_enabled = True
        self.mlb_live_state_cache_seconds = 45   # live feed moves pitch to pitch
        # Pitch-mix enrichment (pybaseball arsenal vs batter whiff/chase proxy).
        self.mlb_pitch_mix_enabled = True
        # Per-prop-type calibration: minimum settled sample before a learned
        # blend weight overrides the static mlb_rolling_blend_weight default.
        self.mlb_calibration_min_sample = 20
        # Operator pins for the per-prop-type rolling-blend weight (None = let
        # calibration learn it from settlements / fall back to the default).
        self.mlb_blend_weight_strikeouts = None
        self.mlb_blend_weight_hr = None
        self.mlb_blend_weight_hits = None

        # ------------------------------------------------------------------
        # Multi-source enrichment (Sprint 14 — all keyless, no signup).
        # Generic data sources usable by any niche; MLB wires all three densely.
        # ------------------------------------------------------------------
        # Weather (Open-Meteo). Forecasts barely move minute-to-minute.
        self.open_meteo_enabled = True
        self.open_meteo_cache_seconds = 1800        # 30 min

        # ESPN public API (injuries/depth/scoreboard — multi-sport).
        self.espn_api_enabled = True
        self.espn_cache_seconds = 600               # 10 min
        self.espn_injury_cache_seconds = 300        # 5 min — injuries update fast

        # PyBaseball (FanGraphs/Baseball-Reference/Statcast). Disk-backed cache
        # because first calls are slow; TTLs reflect how fast each dataset moves.
        self.pybaseball_enabled = True
        self.pybaseball_cache_park_factors_seconds = 86400   # 24h (stable)
        self.pybaseball_cache_team_stats_seconds = 21600     # 6h
        self.pybaseball_cache_player_stats_seconds = 21600   # 6h
        self.pybaseball_cache_splits_seconds = 86400         # 24h
        self.pybaseball_cache_dir = os.environ.get(
            "ONUS4_PYBASEBALL_CACHE", os.path.join(".cache", "pybaseball"))

        # ------------------------------------------------------------------
        # The Odds API (https://the-odds-api.com) — bookmaker CONSENSUS odds.
        # The free tier is 500 credits/month of REAL data. The cheap, high-value
        # path is one /odds request that returns moneyline + totals for every
        # MLB game at once (a few credits); player props (event-odds, one call
        # per game) are deferred to Phase 2 and stay off by default to protect
        # the budget. The source tracks its own monthly credit spend and, when
        # exhausted, degrades to empty (empty_reason='rate_limited') and resumes
        # automatically when the calendar month rolls over — no manual reset.
        # ------------------------------------------------------------------
        self.the_odds_api_enabled = True
        self.the_odds_api_key = os.environ.get("THE_ODDS_API_KEY", "") \
            or os.environ.get("ODDS_API_KEY", "")
        # The provider grants 500 free credits a month on a SEPARATE key
        # alongside a paid plan. Unspent free credits are gone at the rollover,
        # so the pool spends this one FIRST and only then touches the paid
        # allowance. Optional — leave it unset and nothing changes.
        self.the_odds_api_free_key = os.environ.get(
            "THE_ODDS_API_FREE_KEY", "")
        # 480 of the 500, the same headroom the paid budget leaves.
        self.the_odds_api_free_monthly_credit_budget = 480
        self.the_odds_api_base = os.environ.get(
            "THE_ODDS_API_URL", "https://api.the-odds-api.com/v4")
        self.the_odds_api_regions = "us"        # bookmaker region for consensus
        # Featured markets only by default (cheap, all-games-in-one-call).
        self.the_odds_api_markets = ["h2h", "totals"]
        # Monthly credit budget — the source refuses calls once this many credits
        # are spent in the current calendar month. Set for the $30 / 20,000-credit
        # plan with headroom (the source stops at this ceiling and resumes next
        # month). On the free tier drop this back to ~480.
        self.the_odds_api_monthly_credit_budget = 19000
        # Consensus is slow-moving relative to a scan; cache aggressively so a
        # game's props cost credits at most once per this window, not per scan.
        # With full prop coverage the cache is what keeps the budget safe: a
        # 15-game slate × 7 markets refreshed hourly over each game's ~4h window
        # ≈ 12k credits/month, comfortably under 20k.
        self.the_odds_api_cache_seconds = 3600
        # --- Player props (event-odds) ----------------------------------------
        # Player-prop odds are fetched per-event (one call per game) and are far
        # more credit-hungry than the featured all-games call. Phase 2 turns them
        # ON but HARD-CAPS the spend: only the few highest-priority games per day
        # are fetched, the same MonthlyCreditBudget meters every call, and the
        # source degrades to no prop consensus (models stand on their own) once
        # the cap or the monthly budget is hit.
        self.the_odds_api_event_odds_enabled = True
        # The full set of prop markets we model — on the paid plan consensus is a
        # first-class signal on every angle, not a rare prior, so every model gets
        # its market anchor (real edge-vs-market + staking on every card, and a
        # non-sparse per-type ROI track record). Order matches labels
        # ODDS_API_MARKET_KEYS. Each market adds 1 credit per game per refresh;
        # the cache window (above) is what keeps the total in budget.
        self.the_odds_api_player_prop_markets = ["batter_home_runs",
                                                 "batter_hits",
                                                 "batter_total_bases",
                                                 "batter_stolen_bases",
                                                 "batter_walks",
                                                 "batter_hits_runs_rbis",
                                                 "pitcher_strikeouts",
                                                 "pitcher_outs"]
        # WNBA player-prop markets (the 'the_odds_api_wnba' instance's default
        # request set) — the five Chalkboard-style props the basketball niche
        # models. Same market keys as the NBA, so the NBA copy reuses this list.
        self.the_odds_api_wnba_player_prop_markets = [
            "player_points", "player_rebounds", "player_assists",
            "player_threes", "player_points_rebounds_assists"]
        # Firm-or-drop deadline: minutes before tip by which a WNBA angle must be
        # FIRM (a market line calibrated it → calibrated_prob set, stage final)
        # or it's withheld/invalidated — no "line firming up, forever" card left
        # live at tip. Set inside the final-lead window (75) so priced angles
        # finalize while un-priced ones are pulled as the injury report closes.
        self.wnba_firm_deadline_minutes = 45
        # The HARD firm-up cutoff (minutes before tip): at first_pitch − this,
        # a store-driven sweep VOIDS every still-unfirmed early read for the
        # game, so nothing preliminary/unpriced survives to tip and nothing
        # unfirmed can ever be graded. Matches the site's early-read display
        # gate — keep the two in lockstep. Both sports use the same value.
        self.wnba_firm_cutoff_minutes = 60
        self.mlb_firm_cutoff_minutes = 60
        # Quality control: a player's single best lean only publishes when the
        # model's edge (|prob - 0.5|) clears this floor — below it the model has
        # no real read, so it's filler, not a pick. A convincing lean (edge >=
        # 0.06) always survives. The per-game cap is a soft ceiling on published
        # angles (top by conviction). Both trim the one-lean-per-warm-body
        # volume; raise the floor / lower the cap for a stricter board.
        self.wnba_publish_min_edge = 0.035
        self.wnba_max_angles_per_game = 30
        # The attribution feedback dial: when ON, factors the nightly
        # attribution report PROVED unreliable (settled record, holdout-gated)
        # claim less on the next build (bounded dampeners, floor 0.5). OFF by
        # default — flip per sport only after its report has looked stable for
        # a few weeks. The report itself always runs; this gates only whether
        # its dampeners feed back into pricing.
        self.wnba_attribution_feedback_enabled = False
        self.mlb_attribution_feedback_enabled = False
        # The weekly self-audit post (factor scorecard + the week's worst
        # misses audited one by one) to the SYSTEM Discord channel — the
        # operator's improvement feed. On by default; posts only once the
        # sport has a settled attribution sample.
        self.wnba_autopsy_enabled = True
        self.mlb_autopsy_enabled = True
        # The data-confidence dial: when ON, building WITHOUT a layer the data
        # audit has PROVEN load-bearing costs bounded confidence (evidence-
        # sized instead of hand-tuned faith). OFF by default — flip per sport
        # only after the audit's verdicts hold stable across weekly autopsies.
        self.wnba_data_confidence_enabled = False
        self.mlb_data_confidence_enabled = False
        # --- Premier League (the third sport) --------------------------------
        # Quality control: soccer's counting stats are low-count and noisy, so
        # the publish floor starts STRICTER than basketball's and the per-match
        # cap lower. Raise the floor / lower the cap for a tighter board.
        self.epl_publish_min_edge = 0.04
        self.epl_max_angles_per_game = 20
        # The hard firm-up cutoff (minutes before kickoff) — the same contract
        # the site's early-read gate is aligned to. The starting XI drops ~an
        # hour out, so priced-and-confirmed angles exist before this fires.
        self.epl_firm_cutoff_minutes = 60
        self.epl_steam_threshold = 0.03
        # The two learning dials — OFF until EPL's own verdicts stabilize.
        self.epl_attribution_feedback_enabled = False
        self.epl_data_confidence_enabled = False
        self.epl_autopsy_enabled = True
        # The weekly self-audit + marketing. Marketing stays OFF until the
        # board's quality is proven on real settled results (the WNBA lesson).
        self.epl_marketing_enabled = False
        # Cap on how many distinct games per day we'll spend event-odds credits
        # on. On the paid plan this covers a full slate (max ~15 games); the
        # delivery-window filter below concentrates spend on games about to start.
        self.the_odds_api_event_odds_max_games_per_day = 20
        # Only fetch a game's prop consensus once it's within this many hours of
        # first pitch (or already live) — the "delivery window". Keeps credits off
        # games many hours out; later games enter the window as the day advances.
        self.the_odds_api_event_odds_window_hours = 4.0
        # --- Closing-line grading (historical odds; paid plans only) -----------
        # Once a day, grade yesterday's settled published angles against the
        # closing consensus (the snapshot at first pitch): positive CLV = the
        # market moved toward our call after we made it. Historical odds are
        # metered at 10 credits per market per region per event, so the pass
        # requests only the market types actually published per game and stops
        # at this hard DAILY cap (250/day ≈ 7.5k/month on top of ~12k live use,
        # inside the 20k plan). Set enabled=False on the free tier.
        self.the_odds_api_historical_enabled = True
        self.the_odds_api_historical_daily_credit_cap = 250
        # Every MLB player-prop market key the tracked books are KNOWN to list —
        # the publish gate's "is this bet actually placeable" reference. Broader
        # than the requested set above (which is credit-capped): a prop can be
        # offered by the books without us spending credits on its consensus.
        # Sourced from The Odds API market list + the live probe
        # (scripts/probe_mlb_data.py, which enumerates the available-but-
        # unrequested markets). Operator-editable: drop a key here and the gate
        # suppresses that bet type from publication the next scan.
        self.the_odds_api_known_offered_markets = [
            "batter_home_runs", "batter_hits", "batter_total_bases",
            "batter_rbis", "batter_runs_scored", "batter_hits_runs_rbis",
            "batter_singles", "batter_stolen_bases", "batter_walks",
            "batter_strikeouts",
            "pitcher_strikeouts", "pitcher_hits_allowed", "pitcher_walks",
            "pitcher_outs",
        ]

        # Staking (turning a priced angle into a sized bet). Fractional Kelly keeps
        # variance sane; the min edge is the +EV bar an angle must clear vs the
        # market to be flagged a bet; bankroll_units scales the stake output (a
        # Kelly fraction of 0.03 over 100 units = a 3-unit stake).
        self.mlb_kelly_fraction_cap = 0.25
        self.mlb_bankroll_units = 100.0
        self.mlb_min_bet_edge = 0.03

        # ------------------------------------------------------------------
        # SportsDataIO (https://sportsdata.io) — GATED. The free trial returns
        # SCRAMBLED numeric data (scores/stats/odds perturbed 5-20%); only
        # schedules/teams/player identity are real. So this source is built and
        # registered but DISABLED by default: it must never feed scrambled
        # numbers into a model. Flip ``sportsdataio_enabled`` True only with a
        # PAID production key, at which point the numeric feeds become usable.
        # While trialing, ``sportsdataio_allow_identity_only`` may be set True to
        # consume ONLY the non-scrambled identity fields for the crosswalk.
        # ------------------------------------------------------------------
        self.sportsdataio_enabled = False
        self.sportsdataio_allow_identity_only = False
        self.sportsdataio_api_key = os.environ.get("SPORTSDATAIO_API_KEY", "") \
            or os.environ.get("SPORTSDATAIO_KEY", "")
        self.sportsdataio_api_base = os.environ.get(
            "SPORTSDATAIO_API_URL", "https://api.sportsdata.io/v3/mlb")
        self.sportsdataio_cache_seconds = 3600

        # ------------------------------------------------------------------
        # Market memory (Sprint 3) — the intelligence layer
        # ------------------------------------------------------------------
        self.memory_path = os.environ.get("ONUS4_MEMORY", "onus4_memory.sqlite")
        self.learning_min_sample_size = 5      # min outcomes before a learning
        self.learning_min_confidence = 0.65

        # ------------------------------------------------------------------
        # Settlement polling (Sprint 3)
        # ------------------------------------------------------------------
        self.settlement_poll_interval_seconds = 900  # 15 min

        # ------------------------------------------------------------------
        # Scope & prioritization (Sprint 5) — "deep, not wide"
        # ------------------------------------------------------------------
        # Only the top-N prioritized markets per niche per cycle get the full
        # prediction + AI researcher pipeline. The rest are tracked in memory
        # (with their score and reason) but not predicted on.
        self.max_predictions_per_cycle = {"chess": 10, "cs2": 5, "mlb": 15}
        # Per-niche minimum priority score override (MLB has many daily games and
        # a denser slate; the orchestrator reads the global ``priority_min_score``
        # but this records the intended per-niche floors for future use).
        self.priority_min_score_per_niche = {"mlb": 0.25}
        # Markets scoring below this don't get predicted on at all. Sprint 6:
        # the scoring formula now weights research-ability over current
        # liquidity, so the threshold is meaningful again (most Kalshi markets
        # show $0 volume / no quotes until close to event time — that's fine,
        # the edge engine still won't bet without a book).
        self.priority_min_score = 0.25
        # Sprint 6: a no-orderbook market is still worth predicting + tracking
        # early; the edge engine handles "don't bet without quotes" downstream.
        # Set True only to suppress prediction on no-quote markets entirely.
        self.skip_markets_without_quotes = False
        # Too close to close = no time to research; skip.
        self.skip_markets_closing_within_hours = 2
        # Reduce Discord noise: don't post a prioritization embed for cycles
        # that prioritized zero markets (and suppress identical consecutive ones).
        self.report_zero_prioritization = False

        # ------------------------------------------------------------------
        # AI researcher mode (Sprint 5)
        # ------------------------------------------------------------------
        self.ai_research_mode_enabled = True
        self.ai_web_search_enabled = True
        self.web_search_cache_hours = 24
        # Sprint 7 §8: cache AI research per (niche, market, model, quant prob,
        # feature completeness) so repeat predictions across cycles don't re-call
        # the LLM. Invalidates when the quant prob or feature completeness moves.
        self.ai_research_cache_hours = 6

        # ------------------------------------------------------------------
        # Pause / resume (Sprint 5) — the bot remembers what it was doing
        # ------------------------------------------------------------------
        self.recheck_pending_data_on_startup = True

        # ------------------------------------------------------------------
        # CS2 scope (Sprint 5/6) — the niche v1 scope is CS2 only. Future
        # LoL/Valorant additions each graduate to their own niche directory +
        # Discord channel rather than expanding this one.
        # ------------------------------------------------------------------
        self.cs2_v1_games = ["CS2"]

        # ------------------------------------------------------------------
        # Self-improvement layer (Sprint 9 — the audit subsystem)
        # ------------------------------------------------------------------
        # The auditor runs once per hour by default. The user's intent: a high
        # frequency tunes the system fast and clears upgrades; once the system is
        # good it "objectively won't have much to say" and the cadence can drop.
        self.audit_enabled = True
        # The auditor uses AI, so it runs ONCE per day, late at night CT — after
        # the day's games have settled, when there are real outcomes to learn
        # from (an audit at 1 AM before any game has nothing to chew on). It never
        # runs at startup. An operator can also trigger it on demand from the
        # dashboard ("Run audit now") to audit after the last game and shut down
        # without waiting for the nightly run.
        self.audit_daily_run_hour_ct = 23     # 11 PM Central
        self.audit_per_niche_n = 5
        # The auditor has its OWN LLM budget (a separate LLMBudget instance) so it
        # can't starve the prediction loop and vice-versa.
        self.audit_llm_daily_budget_usd = 5.00
        self.audit_llm_max_calls_per_day = 100
        self.audit_llm_max_calls_per_cycle = 40
        self.audit_max_tokens = 4000
        self.audit_max_turns = 4
        self.audit_est_cost_per_call_usd = 0.03   # auditor calls are larger
        # Auditor model defaults to the prediction model unless overridden.
        self.audit_model = os.environ.get("ONUS4_AUDIT_MODEL", self.ai_model)

        # ------------------------------------------------------------------
        # Controlled web search (Sprint 9 §7) — narrow, intentional, ON by
        # default now that the wrapper's rate limits, purpose enforcement, and
        # TTL caching are trusted. Each call must declare a purpose; the purpose
        # is rate-limited and cached by audit/web_search.WebSearch. Setting
        # ONUS4_WEB_SEARCH_ENABLED=false turns it back off — components degrade
        # to "no search" cleanly, never breaking anything else.
        # ------------------------------------------------------------------
        self.web_search_enabled = _env_bool("ONUS4_WEB_SEARCH_ENABLED", True)
        self.web_search_max_uses = 3   # max server-side searches per query

        # ------------------------------------------------------------------
        # Track record — definitive decisions (Sprint 10 §A)
        # ------------------------------------------------------------------
        # A *decision* is the bot's official, point-in-time call on a market,
        # snapshotted on a slower cadence than predictions and preserved untouched
        # when the market settles — the unit of track-record analysis.
        self.decision_interval_seconds = 21600    # commit decisions every 6h
        self.decision_min_confidence = 0.05       # commit even at low confidence
        self.decision_refresh_hours = 24          # re-snapshot at most daily
        self.decision_refresh_delta = 0.05        # ...and only if prob moved >=this
        self.decision_emit_to_discord = True      # settlement embeds (push event)

        # ------------------------------------------------------------------
        # Startup ritual + portfolio management (Sprint 11)
        # ------------------------------------------------------------------
        # The deliberate five-step wake-up sequence the bot runs ONCE before the
        # scheduler's main loop: capability census, data-source health, portfolio
        # reassessment, definitive decisions, auditor priming. Each step is
        # observable in the terminal, recorded to startup_audits, and visible on
        # the dashboard. Any step can be disabled independently.
        self.startup_ritual_enabled = True
        self.startup_data_source_health_check_enabled = True
        # Startup is a cheap wake-up: census + data-source health + settlement
        # reconciliation only. It does NOT force a decision (predict + AI) on
        # every followed prop, and it does NOT prime the auditor — both spent AI
        # at boot (1 AM) on games hours away. Decisions are made per game in its
        # ~60-min window; the audit runs nightly / on demand.
        self.startup_force_decisions = False
        self.startup_audit_prime = False
        self.startup_max_duration_seconds = 180   # cap; partial result if hit
        # Reconcile resolved markets before committing startup decisions so we
        # never price a market that settled while the bot was offline.
        self.settle_at_startup = True

        # Portfolio rotation: a new high-scoring market can displace a lower-
        # scoring follow mid-session, but never one we recently committed to or
        # one closing soon, and at most N per scan cycle.
        self.rotation_enabled = True
        self.rotation_displacement_margin = 0.10
        self.rotation_protected_decision_hours = 24
        self.rotation_protected_closing_hours = 24
        self.rotation_per_cycle_max = 2

        # Decision refresh cadence (Sprint 11 §D): the first refresh after a
        # startup-committed decision is sooner than steady state, so a fresh
        # session confirms its boot call promptly.
        self.decision_refresh_initial_post_startup_hours = 4
        self.decision_refresh_steady_state_hours = 24
        # decision_refresh_delta is shared with Sprint 10 (defined above).

        # Discord push gates for the Sprint 11 events.
        self.discord_emit_startup = True       # startup-ritual summary embed
        self.discord_emit_rotation = True      # portfolio-rotation embeds

        # ------------------------------------------------------------------
        # Live activity + system summary + auditor hygiene (Sprint 12)
        # ------------------------------------------------------------------
        # The /activity page polls Section 1/2 every N seconds (HTMX); Section 3
        # (1h) and 4 (24h) refresh on slower cadences set in the template. The
        # event-stream window is the "past few minutes" the live ticker covers.
        self.activity_refresh_seconds = 5
        self.activity_event_window_minutes = 5
        # The recent_errors ring buffer is capped; the log handler rotates older
        # rows out once this many accumulate.
        self.recent_errors_max_rows = 1000

        # /system-summary export — a single copy-pasteable snapshot.
        self.system_summary_include_config = True
        self.system_summary_max_suggestions = 10
        self.system_summary_max_recent_events = 20

        # Auditor sampling hygiene: bound each niche's audit sample by the
        # timestamp of its most recent capability so the auditor stops
        # re-finding bugs that a recent capability update already fixed. The
        # phantom-suppression window also gates the H5 keyword heuristic.
        self.audit_sample_respect_capabilities = True
        self.audit_phantom_suppression_hours = 4

        # ------------------------------------------------------------------
        # Niches
        # ------------------------------------------------------------------
        # MLB-only focus profile. Chess and CS2 remain fully implemented and can
        # be re-enabled by adding their names back here — disabling a niche is a
        # one-line config change, never a code change (see niches/registry.py).
        # The WNBA runs alongside MLB — same engine, its own ledgers, feed rows
        # tagged sport='wnba' (the site gates who sees them).
        self.enabled_niches = ["mlb", "wnba", "epl"]
        # Gate the chess-only data sources (Lichess, Chess.com). With chess out
        # of ``enabled_niches`` they are dead weight; keeping them off avoids
        # needless startup health probes. Flip True (and re-add "chess" above)
        # to bring the chess niche back online.
        self.enable_chess = False

    @staticmethod
    def _load_niche_webhooks() -> dict:
        """Load per-niche webhooks from env: DISCORD_WEBHOOK_{NICHE_UPPER}.
        Adding a niche later = one entry in this list + the env var.

        Sprint 6: the esports niche was renamed to ``cs2`` (directory, class,
        and key). ``DISCORD_WEBHOOK_CS2`` is canonical; ``DISCORD_WEBHOOK_ESPORTS``
        is still accepted as a backward-compat fallback for the cs2 channel, with
        a one-time deprecation warning telling the operator to rename it. This is
        the ONLY place the old name is honored — nothing else in the system knows
        there was ever a rename.
        """
        import logging
        log = logging.getLogger(__name__)
        result = {}
        for niche in ["chess", "cs2", "mlb", "wnba", "epl"]:
            url = os.environ.get(f"DISCORD_WEBHOOK_{niche.upper()}", "")
            if url:
                result[niche] = url
        if "cs2" not in result:
            legacy = os.environ.get("DISCORD_WEBHOOK_ESPORTS", "")
            if legacy:
                log.warning("DISCORD_WEBHOOK_ESPORTS is deprecated; rename it to "
                            "DISCORD_WEBHOOK_CS2.")
                result["cs2"] = legacy
        return result

    # The env var is read at call time (not cached) so an operator can flip
    # LIVE_TRADING off in the environment and have it take effect on the next
    # Guardian check without a restart.
    @property
    def live_trading_env(self) -> bool:
        return _env_bool("LIVE_TRADING", False)
