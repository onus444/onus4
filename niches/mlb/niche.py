"""MLB niche implementation.

The clean reference for adding a niche (Sprint 13). Everything MLB-specific lives
in this package: ticker parsing, the 30-team crosswalk, the team resolver, the
sabermetric quant models, and the researcher prompt. It reaches outside its own
package only for the shared ``mlb_stats_api`` data source — never into another
niche. Swapping the data provider, or disabling the niche, touches nothing else.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from niches.mlb.labels import canonical_subjects as mlb_canonical_subjects
from niches.mlb.labels import outcome_labels_from_metadata as mlb_outcome_labels
from engine.prediction import Prediction
from niches.base import MarketType, Niche, QuantModel
from niches.mlb.config import MLBConfig
from niches.mlb.discovery import MLBDiscovery
from niches.mlb.game_resolution import MLBGameResolver
from niches.mlb.models.match_winner import MLBMatchWinnerModel
from niches.mlb.models.series_winner import MLBSeriesWinnerModel
from niches.mlb.models.total_runs import MLBTotalRunsModel
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.researcher_prompt import MLB_RESEARCHER_SYSTEM_PROMPT
from niches.mlb.team_resolver import MLBTeamResolver
from venues.base import Market

log = logging.getLogger(__name__)

MLB_SCOPE = (
    "Major League Baseball game, series, and season outcomes — daily game "
    "winners, series winners, total-runs over/under, playoff series, and the "
    "World Series winner. Excludes all other sports, leagues (NFL, NBA, NHL, "
    "soccer), other baseball leagues (NPB, KBO, college), and non-game markets."
)

# Ticker-parser market_type → registered model key.
_TYPE_TO_MODEL = {
    "match_winner": "match_winner",
    "playoff": "match_winner",      # a playoff game is a head-to-head winner
    "series_winner": "series_winner",
    "total_runs": "total_runs",
}


class MLBNiche(Niche):
    name = "mlb"
    data_source_names = ["mlb_stats_api"]

    def __init__(self, config) -> None:
        super().__init__(config)
        self.mlb_cfg = MLBConfig()
        self._last_data_at = 0.0
        # Models read their collaborators from the predict context (built once
        # ``memory`` is injected); constructing them with None keeps the registry
        # cheap and the data handles in one place.
        self.models: dict[str, QuantModel] = {
            "match_winner": MLBMatchWinnerModel(),
            "total_runs": MLBTotalRunsModel(),
            "series_winner": MLBSeriesWinnerModel(),
        }
        self._team_resolver: MLBTeamResolver | None = None
        self._discovery = MLBDiscovery()
        self._research_tools: MLBResearchTools | None = None

    @property
    def researcher_system_prompt(self) -> str:
        return MLB_RESEARCHER_SYSTEM_PROMPT

    def research_tools(self) -> dict:
        """Sprint 14: expose the four MLB enrichment tools (weather, injuries,
        splits, advanced pitcher stats) to the AI researcher. The orchestrator
        registers and dispatches these generically — see niches/mlb/research_tools.py."""
        if self._research_tools is None:
            self._research_tools = MLBResearchTools(
                self._resolver(), normalizers=self.normalizers)
        return self._research_tools.tools()

    @property
    def scope_definition(self) -> str:
        return MLB_SCOPE

    def outcome_labels_from_metadata(self, meta: dict):
        return mlb_outcome_labels(meta)

    def canonical_subjects(self, meta: dict) -> list[str]:
        return mlb_canonical_subjects(meta)

    def match_market(self, market: Market) -> bool:
        text = f" {market.title} {market.niche_hint} ".lower()
        keywords = cfg_get(self.mlb_cfg, "market_keywords", ["mlb"])
        mid = str(getattr(market, "market_id", "") or "").upper()
        return mid.startswith("KXMLB") or any(k in text for k in keywords)

    def classify_market_type(self, series_ticker: str, market) -> MarketType:
        """MLB market shape (Sprint 10 §B) — delegated to the discovery's
        series-aware classifier so the prioritizer prefers the high-learning
        head-to-head and over/under shapes."""
        s = series_ticker or str(getattr(market, "market_id", "") or "")
        return self._discovery.classify_market_type(s, market)

    def predict(self, market: Market) -> Optional[Prediction]:
        """Dispatch to the QuantModel for this market's type. Pure routing — the
        sabermetrics live in ``niches/mlb/models/``. World-series (large-field)
        and unparseable markets abstain (None): the AI may still research them
        standalone, and the edge engine never bets a fabricated number."""
        meta = self._market_metadata(market)
        market_type = meta.get("market_type") or "unknown"
        model_key = _TYPE_TO_MODEL.get(market_type)
        if model_key is None:
            log.info("mlb: no model for market_type %r (%s) — abstaining",
                     market_type, market.market_id)
            return None

        # Authoritative game resolution, ONCE, before any model runs: match the
        # ticker pairing to a real scheduled game so home/away, venue, datetime,
        # and probable starters come from the API (not the ticker convention) and
        # EVERY model (match_winner, total_runs, series_winner) is protected from
        # pricing the wrong game. A published-but-contradicting slate aborts the
        # whole market — pricing the wrong game is worse than not pricing.
        resolution = MLBGameResolver(self._resolver(),
                                     get_source("mlb_stats_api")).resolve(meta)
        if resolution.is_mismatch:
            log.warning("mlb: abstaining on %s (schedule_mismatch) — %s",
                        market.market_id, resolution.note)
            return None
        meta = {**meta, **resolution.metadata_patch()}

        model = self.models[model_key]
        ctx = self._build_context()
        try:
            prediction = model.predict(market, meta, ctx)
        except Exception:  # noqa: BLE001 — one bad market ≠ stop the scan
            log.exception("mlb: model %s crashed on %s",
                          model.model_name, market.market_id)
            return None
        self._last_data_at = time.time()
        if prediction is not None and ctx.get("data_sources_consulted"):
            prediction.data_sources_consulted = ctx["data_sources_consulted"]
        return prediction

    # ---------------------------------------------------- data richness
    def _subject_covered(self, subject) -> bool:
        """The prioritizer asks whether a market's subjects are researchable. For
        MLB that's 'is this a resolvable team?' — checked against the curated
        crosswalk (no network)."""
        if not subject:
            return False
        return self._resolver().resolve(subject) is not None

    # ----------------------------------------------------------- internals
    def _resolver(self) -> MLBTeamResolver:
        if self._team_resolver is None:
            self._team_resolver = MLBTeamResolver(
                memory=self.memory, mlb_api=get_source("mlb_stats_api"))
        return self._team_resolver

    def _build_context(self) -> dict:
        # Sprint 14: hand the models the three enrichment sources alongside the
        # Stats API. Each may be None (source disabled/unregistered) — the
        # enriched match_winner treats every one as optional and degrades to the
        # base pythag+log5+pitcher+home model when they're absent or unhealthy.
        return {
            "memory": self.memory,
            "mlb_stats_api": get_source("mlb_stats_api"),
            "mlb_team_resolver": self._resolver(),
            "open_meteo": get_source("open_meteo"),
            "espn_api": get_source("espn_api"),
            "pybaseball_source": get_source("pybaseball_source"),
            "normalizers": self.normalizers,
            # Sprint 15: models append CanonicalMeta dicts here as they consult
            # normalizers; predict() attaches the list to the Prediction.
            "data_sources_consulted": [],
            "niche_name": "mlb",
        }

    # --------------------------------------------------- one-time data builds
    def bootstrap_team_resolver(self) -> dict:
        """Background bootstrap: warm the data source's 30-team cache and register
        the ``mlb_team_resolver_v1`` capability so any followed markets waiting on
        it get re-evaluated once. The resolver itself is curated and needs no data
        fetch — this only pre-warms the cache and signals readiness. Idempotent
        via the capability ledger.

        Returns ``{"status": "complete"|"already_complete",
        "capability": "mlb_team_resolver_v1"}``."""
        cap = {"capability": "mlb_team_resolver_v1"}
        if (self.memory is not None
                and self.memory.has_capability("mlb_team_resolver_v1", "mlb")):
            return {"status": "already_complete", **cap}
        mlb_api = get_source("mlb_stats_api")
        if mlb_api is not None and hasattr(mlb_api, "get_all_teams"):
            try:
                mlb_api.get_all_teams()   # best-effort cache warm
            except Exception:  # noqa: BLE001 — a dead warm ≠ a failed bootstrap
                log.info("mlb: team cache warm failed (curated map still covers "
                         "all 30 teams)")
        return {"status": "complete", **cap}

    def bootstrap_ticker_parser_v2(self) -> dict:
        """Signal the fixed Kalshi ticker parser (now consuming the 4-digit UTC
        start time real KXMLBGAME tickers carry). Registering the capability has
        the orchestrator sweep every followed/pending MLB market once and
        re-classify it — the markets the old regex left as ``unknown`` reclassify
        to head-to-head and start receiving real predictions. Idempotent via the
        capability ledger (fires exactly once, on first completion)."""
        return {"status": "complete", "capability": "mlb_ticker_parser_v2"}

    def bootstrap_stats_api_health_v2(self) -> dict:
        """Signal the corrected mlb_stats_api health probe (team-lookup based, no
        longer degrading on an empty daily slate). Registering it re-evaluates
        followed MLB markets once so fresh predictions become the relevant sample
        for the auditor's capability-floor. Idempotent via the capability
        ledger."""
        return {"status": "complete", "capability": "mlb_stats_api_health_v2"}

    def backtest(self, limit: int = 200) -> dict:
        """No historical backtest harness yet — MLB calibration accrues from live
        daily settlements (~15/day). Returns an explicit empty result so the
        feedback loop treats it as 'no offline data' rather than erroring."""
        return {"model": "mlb_match_winner_v2", "n": 0,
                "error": "no offline backtest; calibration accrues from live "
                         "settlements"}

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
