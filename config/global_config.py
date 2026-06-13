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
        self.discord_enabled = bool(os.environ.get("DISCORD_WEBHOOK_URL"))
        self.discord_webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "")

        # ------------------------------------------------------------------
        # Niches
        # ------------------------------------------------------------------
        self.enabled_niches = ["chess", "esports"]

    # The env var is read at call time (not cached) so an operator can flip
    # LIVE_TRADING off in the environment and have it take effect on the next
    # Guardian check without a restart.
    @property
    def live_trading_env(self) -> bool:
        return _env_bool("LIVE_TRADING", False)
