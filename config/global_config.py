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
        # The AI may move a quant probability by at most this much, clamped
        # in code regardless of what the model returns.
        self.ai_max_abs_adjustment = 0.08
        self.ai_allow_veto = True
        # Max dynamic data-source calls the AI may request per prediction.
        self.ai_max_data_requests = 4
        self.ai_max_tokens = 2000

        # ------------------------------------------------------------------
        # LLM rate-limit / budget (Sprint 4 — the credit-burn guard).
        # ------------------------------------------------------------------
        # Hard ceilings shared across discovery classification AND the per-
        # prediction AI orchestrator. When a cap is hit the system degrades
        # gracefully (quant-only predictions, keyword-only discovery) and posts
        # a single WARN to the system channel rather than burning credits.
        self.llm_max_calls_per_scan_cycle = 5     # safety net per scan cycle
        self.llm_max_calls_per_day = 200
        self.llm_daily_budget_usd = 2.00          # soft cap: warn 80%, halt 100%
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

        # ------------------------------------------------------------------
        # Reporting behavior
        # ------------------------------------------------------------------
        self.report_all_predictions = True  # embed for EVERY prediction, not just bets
        # Per-scan summary is noisy (fires every scan). In Sprint 4 the
        # orchestrator no longer emits it per scan — it accumulates an hourly
        # rollup instead. The method is retained (gate default-on) for opt-in
        # debugging via report_scan_summary.
        self.report_scan_summary = True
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

        # ------------------------------------------------------------------
        # Discovery (Sprint 3) — autonomous Kalshi market discovery
        # ------------------------------------------------------------------
        self.discovery_interval_scans = 6        # run discovery every N scans
        self.discovery_cache_ttl_seconds = 1800  # 30-min catalog cache
        self.llm_match_confidence_threshold = 0.85
        self.llm_match_max_markets_per_batch = 100
        # When discovery claims nothing for a niche (e.g. catalog fetch failed),
        # fall back to the legacy match_market() pass so the niche isn't blind.
        self.discovery_fallback_to_match = True

        # ------------------------------------------------------------------
        # Esports data (PandaScore — canonical live feed)
        # ------------------------------------------------------------------
        self.pandascore_api_key = os.environ.get("PANDASCORE_API_KEY", "")
        self.pandascore_api_base = os.environ.get(
            "PANDASCORE_API_URL", "https://api.pandascore.co")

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
        self.max_predictions_per_cycle = {"chess": 10, "esports": 5}
        # Markets scoring below this don't get predicted on at all.
        self.priority_min_score = 0.30
        # A market with no orderbook can't be traded — skip it silently until
        # liquidity appears (no "no_quotes" PASS embeds).
        self.skip_markets_without_quotes = True
        # Too close to close = no time to research; skip.
        self.skip_markets_closing_within_hours = 2

        # ------------------------------------------------------------------
        # AI researcher mode (Sprint 5)
        # ------------------------------------------------------------------
        self.ai_research_mode_enabled = True
        self.ai_web_search_enabled = True
        self.web_search_cache_hours = 24

        # ------------------------------------------------------------------
        # Pause / resume (Sprint 5) — the bot remembers what it was doing
        # ------------------------------------------------------------------
        self.recheck_pending_data_on_startup = True

        # ------------------------------------------------------------------
        # Esports scope (Sprint 5) — explicit v1 narrowing to CS2 only.
        # Add games here once data sources for them are configured; each new
        # game graduates to its own niche directory + Discord channel.
        # ------------------------------------------------------------------
        self.esports_v1_games = ["CS2"]

        # ------------------------------------------------------------------
        # Niches
        # ------------------------------------------------------------------
        self.enabled_niches = ["chess", "esports"]

    @staticmethod
    def _load_niche_webhooks() -> dict:
        """Load per-niche webhooks from env: DISCORD_WEBHOOK_{NICHE_UPPER}.
        Adding a niche later = one entry in this list + the env var.

        Sprint 5: the esports niche's v1 scope is CS2-only, and the operator
        renamed the Discord channel ``onus4-esports`` → ``onus4-cs2``. We accept
        both the old (DISCORD_WEBHOOK_ESPORTS) and new (DISCORD_WEBHOOK_CS2)
        env var names. When only the CS2 webhook is set, esports output routes
        to the cs2 channel: the niche still *calls* itself "esports" (the
        framework names a niche by the discipline it studies), but its v1 output
        belongs in the cs2 channel. LoL/Valorant become their own niches later.
        """
        result = {}
        for niche in ["chess", "esports", "cs2"]:
            url = os.environ.get(f"DISCORD_WEBHOOK_{niche.upper()}", "")
            if url:
                result[niche] = url
        if "esports" not in result and "cs2" in result:
            result["esports"] = result["cs2"]
        return result

    # The env var is read at call time (not cached) so an operator can flip
    # LIVE_TRADING off in the environment and have it take effect on the next
    # Guardian check without a restart.
    @property
    def live_trading_env(self) -> bool:
        return _env_bool("LIVE_TRADING", False)
