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
from niches.base import Niche
from niches.cs2 import model as cs2_model
from niches.cs2.config import Cs2Config
from niches.cs2.features import parse_teams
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

    def _resolve_teams(self, market: Market) -> Optional[tuple[str, str]]:
        meta = self._market_metadata(market)
        if meta.get("team_a") and meta.get("team_b"):
            synthetic = f"{meta['team_a']} vs {meta['team_b']}"
            teams = parse_teams(synthetic, self.cs_cfg)
            if teams is not None:
                return teams
            return meta["team_a"], meta["team_b"]
        return parse_teams(market.title, self.cs_cfg)

    def predict(self, market: Market) -> Optional[Prediction]:
        meta = self._market_metadata(market)
        teams = self._resolve_teams(market)
        if teams is None:
            log.debug("cs2: cannot parse teams from %r", market.title)
            return None
        team_a, team_b = teams

        matches = self._match_history("cs2")
        if not matches:
            return None

        self._last_data_at = max((m.get("fetched_at", 0.0) for m in matches),
                                 default=time.time())
        result = cs2_model.win_probability(team_a, team_b, matches, self.cs_cfg)
        if result is None:
            log.info("cs2: insufficient history for %s vs %s", team_a, team_b)
            return None
        prob, confidence, rationale, features = result

        if meta.get("match_type") == "map_winner":
            features = {
                **features,
                "map_number": meta.get("map_number"),
                "note": "match-level Elo used; per-map data not yet available",
            }
            return Prediction(
                niche=self.name,
                market_id=market.market_id,
                venue=market.venue,
                quant_prob=prob,
                model_name=cs2_model.MAP_WINNER_MODEL_NAME,
                confidence=min(0.35, confidence),
                features=features,
                rationale=rationale,
                data_as_of=self._last_data_at,
            )

        return Prediction(
            niche=self.name,
            market_id=market.market_id,
            venue=market.venue,
            quant_prob=prob,
            model_name=cs2_model.MODEL_NAME,
            confidence=confidence,
            features=features,
            rationale=rationale,
            data_as_of=self._last_data_at,
        )

    def backtest(self, limit: int = 200) -> dict:
        matches = self._match_history("cs2")
        if not matches:
            return {"model": cs2_model.MODEL_NAME, "n": 0, "error": "no match data"}
        return cs2_model.backtest(matches, self.cs_cfg, limit)

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
