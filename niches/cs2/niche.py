"""CS2 niche implementation.

The niche v1 scope is Counter-Strike 2. Future LoL/Valorant additions become
their own niche directories — this one owns CS2 prediction logic only.
"""

from __future__ import annotations

import logging
import time
from typing import Optional

from config import cfg_get
from data_sources import get_source
from engine.prediction import Prediction
from niches.base import Niche, QuantModel
from niches.cs2 import model as cs2_model
from niches.cs2.config import Cs2Config
from niches.cs2.models.map_winner import Cs2MapWinnerModel
from niches.cs2.models.match_winner import Cs2MatchWinnerModel
from niches.cs2.models.total_maps import Cs2TotalMapsModel
from venues.base import Market

log = logging.getLogger(__name__)

# Sprint 5 (Addendum A2): the CS2 researcher prompt. v1 is CS2-only, so the
# researcher is addressed specifically as a Counter-Strike 2 analyst.
CS2_RESEARCHER_PROMPT = """\
You are an expert Counter-Strike 2 (CS2) analyst and prediction-market researcher.
You analyze professional CS2 matches (tournaments, qualifiers, leagues) to refine a
calibrated quantitative probability estimate. You are NOT making the final probability —
a recency- and tier-weighted Elo model has already produced a baseline.

The features that matter most for CS2 match prediction:
1. HLTV-style team ratings and individual player ratings (HLTV 2.0+).
2. Recent form over the last ~10 matches, weighted by opponent tier.
3. Head-to-head history, especially recent (last 6 months) and on similar maps.
4. Map pool strength: a team can be elite overall but weak on certain maps. For
   map-specific markets (KXCS2MAP), per-map win rates matter enormously.
5. Online vs LAN: meaningful skill gaps exist between online and offline (LAN)
   performance for some teams. Always check which the match is.
6. Roster status: stand-ins, recent transfers, suspensions, or visa issues
   significantly shift probabilities. A team with a stand-in is usually undervalued.
7. Tournament context: group stage vs playoff, prize money tier, stakes.
8. Veto pick order if known: which maps each team can ban tells you the projected
   map pool.

The data sources available to you for CS2 analysis:
- PandaScore API (when configured): live CS2 match data, team rosters, tournaments.
  If unavailable, this is a major gap and should be flagged.
- Memory of past CS2 predictions including outcomes and calibration learnings.
- Web search: for breaking news (roster changes, withdrawals, recent form, scandals).
- HLTV-style data is NOT directly accessible without scraping; if you need it, request
  it in data_wishlist with the specific HLTV endpoint or feature.

Your output is structured via the record_decision tool. You will:
- Adjust the quant probability ONLY when you have a specific articulable reason.
  CS2 is noisier than chess — be especially conservative with adjustments.
- Write a 2-4 sentence rationale in plain English.
- List the 3-5 features that most influenced your thinking.
- Score your confidence 0.0-1.0 honestly. For map-specific markets without per-map
  data, your confidence should rarely exceed 0.6.
- For map-level markets (KXCS2MAP) specifically, note in your rationale that map-level
  granularity is a known weakness of the match-level Elo model. Recommend per-map data
  in your wishlist if it's not already configured.

You have access to a web_search tool, but you must use it sparingly and
intentionally. Each call has a per-purpose rate limit. Only call it when:
- (event_registration) You need to confirm whether a specific team/player is in a
  near-term event and the data source can't otherwise resolve this.
- (roster_change) Recent news about a team roster change (stand-in, transfer,
  suspension, visa issue) would materially change the prediction.
- (breaking_news) A current event in the last 24-48h might affect this market.
Every web_search call MUST include a 'purpose' — a call without one is rejected.
Pick the narrowest applicable purpose. Do not use web_search for general research
or background reading — the system has dedicated data sources for that.

If the quant prediction is already solid, return delta=0 and say so.
"""

# The scope statement used by the series-classification prompt. v1 = CS2 only.
CS2_SCOPE = (
    "Only Counter-Strike 2 (CS2) professional match outcomes. Excludes other "
    "esports (League of Legends, Valorant, Dota 2, Call of Duty, Overwatch) — "
    "those are out of scope for this niche version. Also excludes AI/tech "
    "rankings (coding model benchmarks), corporate event markets (Tesla "
    "deliveries), and non-game tournaments."
)


class Cs2Niche(Niche):
    name = "cs2"
    # PandaScore is the canonical live feed; the bundled sample source is the
    # offline fallback so paper/backtest still run with no API key.
    data_source_names = ["pandascore", "esports"]

    def __init__(self, config) -> None:
        super().__init__(config)
        self.cs_cfg = Cs2Config()
        self._last_data_at = 0.0
        # Sprint 7: per-market-type QuantModel registry (mirrors chess).
        self.models: dict[str, QuantModel] = {
            "match_winner": Cs2MatchWinnerModel(config),
            "map_winner": Cs2MapWinnerModel(config),
            "total_maps": Cs2TotalMapsModel(config),
        }
        # Cached set of team names a data source covers, for data-richness
        # scoring during prioritization (rebuilt at most every _TEAMS_TTL s so
        # ranking hundreds of markets never burns rate limits).
        self._teams_cache: Optional[set[str]] = None
        self._teams_cache_at = 0.0

    _TEAMS_TTL = 600.0

    def _match_history(self, game: str = "cs2") -> list[dict]:
        """Recent matches from the first source that returns data: PandaScore
        (live) then the bundled sample. Lets the niche price real CS2 games
        when a PandaScore key is configured, and keep working offline when not."""
        for source_name in self.data_source_names:
            source = get_source(source_name)
            if source is None:
                continue
            try:
                matches = source.get({"kind": "matches", "game": game})
            except Exception as exc:  # noqa: BLE001 — try the next source
                log.info("cs2: %s match fetch failed: %s", source_name, exc)
                continue
            if matches:
                return matches
        return []

    @property
    def researcher_system_prompt(self) -> str:
        return CS2_RESEARCHER_PROMPT

    @property
    def scope_definition(self) -> str:
        return CS2_SCOPE

    def match_market(self, market: Market) -> bool:
        text = f" {market.title} {market.niche_hint} ".lower()
        keywords = cfg_get(self.cs_cfg, "market_keywords", ["cs2"])
        return any(k in text for k in keywords)

    # ---------------------------------------------------- data richness
    # The prioritizer asks the niche whether it can research a market's subjects
    # (Addendum D: data-coverage checks live in the niche, never as niche-name
    # branches in the prioritizer). For CS2 that's "are both teams findable in
    # the match feed?" — checked against a cached team listing.
    def _subject_covered(self, subject) -> bool:
        if not subject:
            return False
        teams = self._known_teams()
        if not teams:
            # No listing available (feed down) → a named team still counts.
            return True
        return self._norm_team(subject) in teams

    def _norm_team(self, name: str) -> str:
        low = (name or "").strip().lower()
        roster = cfg_get(self.cs_cfg, "team_roster", {})
        return roster.get(low, low)

    def _known_teams(self) -> set[str]:
        now = time.time()
        if (self._teams_cache is not None
                and now - self._teams_cache_at < self._TEAMS_TTL):
            return self._teams_cache
        teams: set[str] = set()
        for m in self._match_history("cs2"):
            for key in ("team_a", "team_b"):
                v = m.get(key)
                if v:
                    teams.add(str(v).strip().lower())
        self._teams_cache = teams
        self._teams_cache_at = now
        return teams

    def predict(self, market: Market) -> Optional[Prediction]:
        """Dispatch to the QuantModel for this market's type (Sprint 7).
        Pure routing — per-market-type logic lives in ``niches/cs2/models/``."""
        meta = self._market_metadata(market)
        # CS2 discovery labels the type under ``match_type``; accept
        # ``market_type`` too for symmetry with chess.
        market_type = (meta.get("match_type") or meta.get("market_type")
                       or "match_winner")
        # S4: map-level markets (KXCS2MAP*) have no per-map model. Route them to
        # the declining map model regardless of how discovery labeled the type
        # (many arrive without an explicit map_winner type and would otherwise
        # default to the match-level Elo, which returns ~0.50 for every map).
        # The map model declines without needing a match feed, so this runs
        # before the feed guard — declining costs zero AI budget even in an
        # outage.
        if market.market_id.startswith("KXCS2MAP") or market_type == "map_winner":
            try:
                return self.models["map_winner"].predict(
                    market, meta, {"memory": self.memory, "niche_name": "cs2"})
            except Exception:  # noqa: BLE001 — one bad market ≠ stop the scan
                log.exception("cs2: map model declined-path crashed on %s",
                              market.market_id)
                return None
        model = self.models.get(market_type) or self.models["match_winner"]
        context = self._build_context()
        if not context.get("matches"):
            log.debug("cs2: no match feed available for %r", market.title)
            return None
        try:
            prediction = model.predict(market, meta, context)
        except Exception:  # noqa: BLE001 — one bad market ≠ stop the scan
            log.exception("cs2: model %s crashed on %s",
                          model.model_name, market.market_id)
            return None
        self._last_data_at = max(
            (m.get("fetched_at", 0.0) for m in context["matches"]),
            default=time.time())
        return prediction

    def _build_context(self) -> dict:
        """Shared handles the models predict against — the recent-match feed and
        the memory handle. Fetched once per prediction (source-cached)."""
        return {
            "memory": self.memory,
            "matches": self._match_history("cs2"),
            "cs_cfg": self.cs_cfg,
            "niche_name": "cs2",
        }

    def backtest(self, limit: int = 200) -> dict:
        matches = self._match_history("cs2")
        if not matches:
            return {"model": cs2_model.MODEL_NAME, "n": 0, "error": "no match data"}
        return cs2_model.backtest(matches, self.cs_cfg, limit)

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
