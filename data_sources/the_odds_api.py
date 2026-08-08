"""The Odds API — bookmaker CONSENSUS odds, one instance per sport
(https://the-odds-api.com).

A dumb pipe (no prediction logic): it fetches sportsbook odds for one sport's
games and reduces the many bookmakers to a single median consensus per outcome.
A niche treats that consensus as a sharp external prior to anchor its quant
against. The class is SPORT-PARAMETERIZED: the default instance is MLB
(``baseball_mlb``); a second registered instance serves basketball
(``basketball_wnba``, later ``basketball_nba``) under its own source name. All
instances share ONE monthly credit budget, because The Odds API meters per API
key — not per sport.

Budget discipline is the defining feature here. The free tier is 500 credits per
calendar month; one ``/odds`` request returns moneyline + totals for EVERY MLB
game at once and costs ``len(markets) * len(regions)`` credits (2 with the
defaults), so the whole slate is a few credits per refresh. A persistent monthly
:class:`MonthlyCreditBudget` refuses calls once the configured ceiling is hit —
``fetch`` then returns a ``rate_limited`` marker and ``normalize`` yields ``[]``,
so the niche degrades cleanly to quant-only. On the calendar rollover the budget
key changes and live data resumes automatically with no manual reset.

Player props (event-odds, one call per game) are intentionally NOT fetched here —
they are expensive in credits and belong to Phase 2.
"""

from __future__ import annotations

import logging
import statistics
import time
from collections import Counter
from typing import Any

from config import cfg_get
from data_sources.base import DataSource, SourceHealth
from data_sources.odds_credit_pool import CreditPool, KeyTier

log = logging.getLogger(__name__)

# The Odds API sport key for Major League Baseball — the default instance.
SPORT_KEY = "baseball_mlb"

# The budget bucket every instance shares: The Odds API meters credits per API
# KEY, so the MLB and basketball instances must draw from one tracked pool or
# the plan's allowance would be double-counted.
_BUDGET_KEY = "the_odds_api"


class TheOddsAPISource(DataSource):
    name = "the_odds_api"
    description = (
        "Bookmaker consensus odds for ONE sport per instance (The Odds API; "
        "the default instance is MLB, 'the_odds_api_wnba' serves WNBA). Query "
        "{kind: 'odds'} returns one record per upcoming game with the "
        "median moneyline (h2h) and totals (over/under) across US sportsbooks — "
        "a sharp external prior for the niche's quant. Event-odds queries fetch "
        "player props per game. Requires THE_ODDS_API_KEY; every instance "
        "shares one monthly credit budget (the provider meters per key) and "
        "stops calling when it's spent, resuming next month."
    )
    # Polite spacing; the budget guard is the real limiter, not the interval.
    min_request_interval = 2.0
    cache_ttl = 3600.0

    def __init__(self, config=None, memory=None, *, sport_key: str | None = None,
                 name: str | None = None,
                 default_prop_markets: list | None = None) -> None:
        super().__init__()
        # Per-instance identity: the default instance keeps the class name
        # ("the_odds_api", MLB); a second sport registers under its own name
        # (e.g. "the_odds_api_wnba") with its Odds-API sport key.
        if name:
            self.name = name
        self.sport_key = sport_key or SPORT_KEY
        self.base_url = cfg_get(config, "the_odds_api_base",
                                "https://api.the-odds-api.com/v4").rstrip("/")
        self.api_key = cfg_get(config, "the_odds_api_key", "")
        self.regions = cfg_get(config, "the_odds_api_regions", "us")
        self.markets = cfg_get(config, "the_odds_api_markets",
                               ["h2h", "totals"])
        self.cache_ttl = float(cfg_get(config, "the_odds_api_cache_seconds",
                                       3600.0))
        budget = cfg_get(config, "the_odds_api_monthly_credit_budget", 480)
        # TWO keys, spent free-first. The provider grants 500 free credits a
        # month on a SEPARATE key alongside a paid plan, and unspent free
        # credits are simply gone at the rollover — so they go first. Each key
        # is metered under its own name (separate allowances at the provider),
        # and BOTH meters are shared across sport instances, because the
        # provider meters per KEY, not per sport.
        self.pool = CreditPool([
            KeyTier(meter=f"{_BUDGET_KEY}_free",
                    key=cfg_get(config, "the_odds_api_free_key", ""),
                    budget=int(cfg_get(
                        config, "the_odds_api_free_monthly_credit_budget",
                        480) or 0)),
            KeyTier(meter=_BUDGET_KEY, key=self.api_key,
                    budget=int(budget or 0)),
        ], memory=memory)
        self.has_key = self.pool.has_key
        # Player props / event-odds seam, off by default.
        self.event_odds_enabled = bool(
            cfg_get(config, "the_odds_api_event_odds_enabled", False))
        self.player_prop_markets = default_prop_markets or cfg_get(
            config, "the_odds_api_player_prop_markets", ["batter_home_runs"])

    # ------------------------------------------------------------------
    def _estimated_cost(self) -> int:
        """Credits a featured-markets ``/odds`` call will cost: one per market
        per region (The Odds API's documented metering)."""
        markets = self.markets if isinstance(self.markets, (list, tuple)) \
            else [self.markets]
        n_regions = len([r for r in str(self.regions).split(",") if r.strip()])
        return max(1, len(markets)) * max(1, n_regions)

    def fetch(self, query: dict) -> Any:
        kind = (query or {}).get("kind", "odds")
        if not self.has_key:
            return {"backend": "nokey", "data": []}
        if kind == "event_odds":
            return self._fetch_event_odds(query or {})
        if kind == "historical_events":
            return self._fetch_historical_events(query or {})
        if kind == "historical_event_odds":
            return self._fetch_historical_event_odds(query or {})
        if kind != "odds":
            # Only featured-market odds are supported in Phase A.
            return {"backend": "unsupported", "kind": kind, "data": []}
        cost = self._estimated_cost()
        tier = self.pool.select(cost)
        if tier is None:
            log.warning("the_odds_api: every monthly allowance is spent (%s) — "
                        "degrading to no consensus until next month",
                        self.pool.describe())
            return {"backend": "rate_limited", "data": []}
        markets = ",".join(self.markets) if isinstance(
            self.markets, (list, tuple)) else str(self.markets)
        url = f"{self.base_url}/sports/{self.sport_key}/odds"
        params = {"regions": self.regions, "markets": markets,
                  "oddsFormat": "decimal", "apiKey": tier.key}
        try:
            resp = self._session.get(url, params=params, timeout=15.0)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 — a dead feed ≠ a crash
            log.info("the_odds_api: fetch failed: %s", exc)
            return {"backend": "error", "data": [], "detail": str(exc)[:200]}
        # Charge the budget by the provider-reported actual cost when available,
        # else by our estimate — never trust the header over our own running sum.
        last = _header_int(resp, "x-requests-last")
        remaining = _header_int(resp, "x-requests-remaining")
        self.pool.record(tier, last if last is not None else cost, remaining)
        return {"backend": "api", "kind": kind, "data": data}

    def _event_odds_cost(self, markets) -> int:
        """Credits one event-odds call costs: one per prop market per region."""
        mkts = markets if isinstance(markets, (list, tuple)) else [markets]
        n_regions = len([r for r in str(self.regions).split(",") if r.strip()])
        return max(1, len(mkts)) * max(1, n_regions)

    def historical_event_odds_cost(self, markets) -> int:
        """Credits one HISTORICAL event-odds snapshot costs: The Odds API meters
        historical odds at 10 per market per region per event. Public so the
        caller (the CLV grader) can budget a day's grading before spending."""
        return 10 * self._event_odds_cost(markets)

    def _fetch_historical_events(self, query: dict) -> Any:
        """The events snapshot at a past instant (``date`` ISO-8601) — used to
        map yesterday's games to Odds-API event ids. Documented cost: 1 credit
        (0 when no events). Budget-gated like everything else."""
        date = query.get("date")
        if not date:
            return {"backend": "error", "kind": "historical_events",
                    "data": [], "detail": "no date"}
        tier = self.pool.select(1)
        if tier is None:
            return {"backend": "rate_limited", "kind": "historical_events",
                    "data": []}
        url = f"{self.base_url}/historical/sports/{self.sport_key}/events"
        params = {"date": str(date), "apiKey": tier.key}
        return self._get_and_record(url, params, "historical_events", 1, tier)

    def _fetch_historical_event_odds(self, query: dict) -> Any:
        """One game's player-prop odds AS OF a past instant (``date`` ISO-8601)
        — the closing-line read the CLV grader consumes. Costs 10 per market
        per region; callers keep the market list to exactly the prop types they
        published for the game, and enforce their own daily credit cap on top
        of the shared monthly budget."""
        event_id, date = query.get("event_id"), query.get("date")
        if not event_id or not date:
            return {"backend": "error", "kind": "historical_event_odds",
                    "data": [], "detail": "need event_id + date"}
        markets = query.get("markets") or self.player_prop_markets
        cost = self.historical_event_odds_cost(markets)
        tier = self.pool.select(cost)
        if tier is None:
            log.warning("the_odds_api: allowances spent — skipping historical "
                        "odds for %s (%s)", event_id, self.pool.describe())
            return {"backend": "rate_limited", "kind": "historical_event_odds",
                    "data": []}
        mkts = ",".join(markets) if isinstance(markets, (list, tuple)) \
            else str(markets)
        url = (f"{self.base_url}/historical/sports/{self.sport_key}/events/"
               f"{event_id}/odds")
        params = {"date": str(date), "regions": self.regions, "markets": mkts,
                  "oddsFormat": "decimal", "apiKey": tier.key}
        return self._get_and_record(url, params, "historical_event_odds", cost,
                                    tier)

    def _get_and_record(self, url: str, params: dict, kind: str,
                        est_cost: int, tier) -> Any:
        """Shared GET + budget accounting for the historical endpoints."""
        try:
            resp = self._session.get(url, params=params, timeout=20.0)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 — a dead feed ≠ a crash
            log.info("the_odds_api: %s fetch failed: %s", kind, exc)
            return {"backend": "error", "kind": kind, "data": [],
                    "detail": str(exc)[:200]}
        last = _header_int(resp, "x-requests-last")
        remaining = _header_int(resp, "x-requests-remaining")
        self.pool.record(tier, last if last is not None else est_cost,
                         remaining)
        return {"backend": "api", "kind": kind, "data": data}

    def _fetch_event_odds(self, query: dict) -> Any:
        """Player-prop odds for ONE game (event-scoped, credit-hungry). Gated by
        ``the_odds_api_event_odds_enabled`` and the SAME monthly budget as
        featured odds; the per-day game cap is enforced by the caller (the niche
        prop-consensus layer) so this just meters and fetches one event."""
        if not self.event_odds_enabled:
            return {"backend": "disabled", "kind": "event_odds", "data": []}
        event_id = query.get("event_id")
        if not event_id:
            return {"backend": "error", "kind": "event_odds", "data": [],
                    "detail": "no event_id"}
        markets = query.get("markets") or self.player_prop_markets
        cost = self._event_odds_cost(markets)
        tier = self.pool.select(cost)
        if tier is None:
            log.warning("the_odds_api: allowances spent — skipping event-odds "
                        "for %s (%s)", event_id, self.pool.describe())
            return {"backend": "rate_limited", "kind": "event_odds", "data": []}
        mkts = ",".join(markets) if isinstance(markets, (list, tuple)) \
            else str(markets)
        url = f"{self.base_url}/sports/{self.sport_key}/events/{event_id}/odds"
        params = {"regions": self.regions, "markets": mkts,
                  "oddsFormat": "decimal", "apiKey": tier.key}
        try:
            resp = self._session.get(url, params=params, timeout=15.0)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 — a dead feed ≠ a crash
            log.info("the_odds_api: event-odds fetch failed: %s", exc)
            return {"backend": "error", "kind": "event_odds", "data": [],
                    "detail": str(exc)[:200]}
        last = _header_int(resp, "x-requests-last")
        remaining = _header_int(resp, "x-requests-remaining")
        self.pool.record(tier, last if last is not None else cost, remaining)
        return {"backend": "api", "kind": "event_odds", "data": data}

    def normalize(self, raw: Any) -> list[dict]:
        if not isinstance(raw, dict) or raw.get("backend") != "api":
            return []
        if raw.get("kind") == "event_odds":
            return self._normalize_event_odds(raw.get("data"))
        if raw.get("kind") == "historical_events":
            return self._normalize_historical_events(raw.get("data"))
        if raw.get("kind") == "historical_event_odds":
            # Historical payloads wrap the event under snapshot metadata
            # ({timestamp, previous_timestamp, ..., data: {event}}).
            payload = raw.get("data")
            inner = payload.get("data") if isinstance(payload, dict) else None
            return self._normalize_event_odds(inner
                                              if inner is not None else payload)
        now = time.time()
        out: list[dict] = []
        for game in raw.get("data", []) or []:
            home = game.get("home_team")
            away = game.get("away_team")
            if not home or not away:
                continue
            h2h, totals = self._consensus(game.get("bookmakers", []) or [],
                                          home, away)
            out.append({
                "source": self.name,
                "record_type": "game_odds",
                "event_id": game.get("id"),
                "home_team": home,
                "away_team": away,
                "commence_time": game.get("commence_time"),
                "h2h": h2h,            # {home_dec, away_dec, books}
                "totals": totals,      # {point, over_dec, under_dec, books}
                "fetched_at": now,
            })
        return out

    @staticmethod
    def _normalize_historical_events(payload: Any) -> list[dict]:
        """Flat event-identity records from a historical events snapshot
        ({timestamp, ..., data: [events]} — or a bare list, tolerated)."""
        events = payload.get("data") if isinstance(payload, dict) else payload
        out: list[dict] = []
        for e in events or []:
            if not isinstance(e, dict) or not e.get("id"):
                continue
            out.append({
                "source": "the_odds_api",
                "record_type": "historical_event",
                "event_id": e.get("id"),
                "home_team": e.get("home_team"),
                "away_team": e.get("away_team"),
                "commence_time": e.get("commence_time"),
            })
        return out

    # ----------------------------------------------------------- internals
    @staticmethod
    def _consensus(bookmakers: list, home: str, away: str
                   ) -> tuple[dict, dict]:
        """Median decimal odds across books for h2h (home/away) and totals
        (over/under at the modal line). Empty dicts when a market is absent."""
        home_prices: list[float] = []
        away_prices: list[float] = []
        # Group totals by line point so the median over/under is computed at the
        # line the most books actually posted.
        over_by_point: dict[float, list[float]] = {}
        under_by_point: dict[float, list[float]] = {}
        point_counts: Counter = Counter()
        for bk in bookmakers:
            for mkt in bk.get("markets", []) or []:
                key = mkt.get("key")
                outcomes = mkt.get("outcomes", []) or []
                if key == "h2h":
                    for o in outcomes:
                        price = _as_float(o.get("price"))
                        if price is None:
                            continue
                        if o.get("name") == home:
                            home_prices.append(price)
                        elif o.get("name") == away:
                            away_prices.append(price)
                elif key == "totals":
                    for o in outcomes:
                        price = _as_float(o.get("price"))
                        point = _as_float(o.get("point"))
                        if price is None or point is None:
                            continue
                        point_counts[point] += 1
                        if str(o.get("name")).lower() == "over":
                            over_by_point.setdefault(point, []).append(price)
                        elif str(o.get("name")).lower() == "under":
                            under_by_point.setdefault(point, []).append(price)
        h2h: dict = {}
        if home_prices and away_prices:
            h2h = {"home_dec": _median(home_prices),
                   "away_dec": _median(away_prices),
                   "books": min(len(home_prices), len(away_prices))}
        totals: dict = {}
        if point_counts:
            point = point_counts.most_common(1)[0][0]
            overs = over_by_point.get(point, [])
            unders = under_by_point.get(point, [])
            if overs and unders:
                totals = {"point": point, "over_dec": _median(overs),
                          "under_dec": _median(unders),
                          "books": min(len(overs), len(unders))}
        return h2h, totals

    @staticmethod
    def _normalize_event_odds(event: Any) -> list[dict]:
        """One de-vigged consensus record per (player, prop market). The Odds API
        event-odds payload groups player props under each bookmaker's markets,
        with the player in each outcome's ``description``:

          - Yes/No props (``batter_home_runs``) → ``prob`` = P(yes).
          - Over/Under props at a ``point`` (``batter_hits``,
            ``pitcher_strikeouts``, total bases, walks, ...) → ``prob`` = P(over).

        Prices are de-vigged two-way per book, then the median across books is
        the consensus. Empty list when the payload has no usable props."""
        if not isinstance(event, dict):
            return []
        now = time.time()
        # (market_key, player, point) -> {"over": [probs], "books": n}
        agg: dict[tuple, list[float]] = {}
        points: dict[tuple, float] = {}
        # The OFFERED prices per side (decimal, vig included) — kept alongside
        # the de-vigged prob so a consumer can judge EV at the price a bettor
        # actually gets, and display the real book line, not just the fair one.
        offers: dict[tuple, dict] = {}
        for bk in event.get("bookmakers", []) or []:
            for mkt in bk.get("markets", []) or []:
                key = str(mkt.get("key") or "")
                # Any player-prop market (MLB's batter_*/pitcher_*, basketball's
                # player_*): the de-vig is generic over the two complementary
                # sides (Yes/No or Over/Under), so a newly REQUESTED market
                # works without a whitelist edit here — the credit-capped
                # request list decides what's fetched, not this parser.
                if not key.startswith(("batter_", "pitcher_", "player_")):
                    continue
                # Group this book's outcomes by player so we can de-vig the
                # two complementary sides (Yes/No or Over/Under) together.
                by_player: dict[str, dict] = {}
                for o in mkt.get("outcomes", []) or []:
                    player = o.get("description") or o.get("participant")
                    price = _as_float(o.get("price"))
                    side = str(o.get("name", "")).lower()
                    if not player or price is None or price <= 1.0:
                        continue
                    slot = by_player.setdefault(player, {})
                    slot[side] = price
                    pt = _as_float(o.get("point"))
                    if pt is not None:
                        slot["point"] = pt
                for player, slot in by_player.items():
                    prob, point = _devig_prop(key, slot)
                    if prob is None:
                        continue
                    agg_key = (key, player, point)
                    agg.setdefault(agg_key, []).append(prob)
                    if point is not None:
                        points[agg_key] = point
                    off = offers.setdefault(agg_key, {"pos": [], "neg": []})
                    pos_price, neg_price = _offer_prices(slot)
                    if pos_price is not None:
                        off["pos"].append(pos_price)
                    if neg_price is not None:
                        off["neg"].append(neg_price)
        out: list[dict] = []
        for (key, player, point), probs in agg.items():
            if not probs:
                continue
            off = offers.get((key, player, point)) or {"pos": [], "neg": []}
            out.append({
                "source": "the_odds_api",
                "record_type": "player_prop_odds",
                "event_id": event.get("id"),
                "market_key": key,
                "player": player,
                "prob": _median(probs),
                "point": point,
                "books": len(probs),
                # Median OFFERED decimal price per side (vig included; None when
                # the side wasn't quoted): pos = Yes/Over, neg = No/Under.
                "pos_dec": _median(off["pos"]) if off["pos"] else None,
                "neg_dec": _median(off["neg"]) if off["neg"] else None,
                "fetched_at": now,
            })
        return out

    def health_check(self) -> SourceHealth:
        if not self.has_key:
            return SourceHealth(self.name, False, 0.0,
                                detail="no THE_ODDS_API_KEY — MLB runs without "
                                       "bookmaker consensus")
        if self.pool.select(self._estimated_cost()) is None:
            return SourceHealth(
                self.name, False, 0.0,
                detail=f"every monthly allowance spent ({self.pool.describe()})"
                       "; resumes next month")
        # Don't burn a credit on a health probe — report healthy by configuration.
        return SourceHealth(self.name, True, 0.0,
                            detail=f"{self.pool.remaining()} credits "
                                   f"remaining this month",
                            last_success_at=self._last_success_at)


def _header_int(resp, name: str) -> int | None:
    try:
        val = resp.headers.get(name)
        return int(float(val)) if val is not None else None
    except (TypeError, ValueError):
        return None


def _as_float(val) -> float | None:
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _devig_prop(market_key: str, slot: dict) -> tuple[float | None, float | None]:
    """De-vig one book's two-way player-prop prices into the probability of the
    positive side (Yes for a yes/no prop, Over for an over/under one) and the
    line ``point``. Generic across prop markets: whichever complementary pair
    the book posted decides the shape, so every requested market (home runs,
    hits, total bases, strikeouts, stolen bases, walks, H+R+RBI, ...) de-vigs
    through this one rule.

    Returns ``(None, None)`` when the complementary side is missing, so a
    one-sided quote never produces a vig-inflated probability."""
    point = slot.get("point")
    for pos_side, neg_side in (("yes", "no"), ("over", "under")):
        pos_price, neg_price = slot.get(pos_side), slot.get(neg_side)
        if not pos_price or not neg_price:
            continue
        pos = 1.0 / pos_price
        return pos / (pos + 1.0 / neg_price), point
    return None, None


def _offer_prices(slot: dict) -> tuple[float | None, float | None]:
    """One book's OFFERED decimal prices for the (positive, negative) sides of a
    prop — (Yes, No) or (Over, Under), whichever pair the book posted. These are
    the real, vig-included prices a bettor gets, kept alongside the de-vigged
    prob. ``(None, None)`` when no complementary pair exists (mirrors
    ``_devig_prop``'s abstention)."""
    for pos_side, neg_side in (("yes", "no"), ("over", "under")):
        pos, neg = slot.get(pos_side), slot.get(neg_side)
        if pos and neg:
            return float(pos), float(neg)
    return None, None


def _median(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0
