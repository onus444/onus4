"""AI-assisted learning of Kalshi player-prop ticker structure — run once, then
parse forever.

Single responsibility: the FIRST time a market under a newly matched series
can't be parsed deterministically, interpret it with the cheap discovery-tier
LLM (forced tool_use, mirroring ``NicheMarketMatcher``), then persist what was
learned (the ``market_type`` and a small extraction ``template``) keyed by the
series prefix. Every later market in that series is parsed by
``prop_interpreter`` with no LLM cost, and the verdict survives restarts.

This exists because Kalshi's player-prop ticker layout is not known up front and
cannot be hand-verified — the system has to discover it. The learner is the only
component that may spend an LLM credit on a ticker, it does so at most once per
series (positive OR negative verdicts are cached), and it degrades to None
whenever the LLM is disabled or the shared budget is spent.
"""

from __future__ import annotations

import logging
from typing import Optional

from config import cfg_get
from niches.mlb.labels import PLAYER_PROP_TYPES
from niches.mlb.prop_interpreter import field_value, interpret

log = logging.getLogger(__name__)

# Sentinel ``market_type`` persisted for a series the LLM judged is NOT a player
# prop we model — cached so the series is never sent to the LLM again.
NOT_A_PROP = "not_player_prop"

_PROP_TYPE_TO_MARKET = {
    "home_run": "player_home_run",
    "hits": "player_hits",
    "strikeouts": "player_strikeouts",
}

# Prop types that carry an over/under numeric line (vs the yes/no home-run prop).
_OVER_UNDER_MARKETS = ("player_hits", "player_strikeouts")

INTERPRET_PROP_TOOL = {
    "name": "interpret_prop",
    "description": ("Interpret a single Kalshi MLB market and report whether it "
                    "is a player prop this system models (batter home run, "
                    "batter hits over/under, or pitcher strikeouts over/under), "
                    "naming the player and any line."),
    "input_schema": {
        "type": "object",
        "properties": {
            "is_player_prop": {"type": "boolean"},
            "prop_type": {"type": "string",
                          "enum": ["home_run", "hits", "strikeouts", "other"]},
            "player_name": {"type": "string",
                            "description": "Full name of the player (the batter, "
                                           "or the pitcher for strikeouts), or "
                                           "empty."},
            "line": {"type": "number",
                     "description": "Over/under line for a hits or strikeouts "
                                    "prop; omit for yes/no home-run props."},
            "opponent_team": {"type": "string",
                              "description": "Opposing team if named, else empty."},
            "game_date": {"type": "string",
                          "description": "ISO date if present, else empty."},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["is_player_prop", "prop_type", "player_name", "confidence"],
    },
}

_SYSTEM_PROMPT = (
    "You identify the structure of Kalshi MLB markets so an autonomous system "
    "can parse them. You are given ONE market (its ticker, title, and "
    "subtitle). Decide if it is a player prop this system models:\n"
    "- 'home_run': will a specific batter hit a home run (yes/no),\n"
    "- 'hits': a specific batter's hits over/under a numeric line, or\n"
    "- 'strikeouts': a specific pitcher's strikeouts over/under a numeric line.\n"
    "Anything else (team winners, totals, total bases, hits+runs+RBIs, "
    "multi-player, season awards) is prop_type='other' with "
    "is_player_prop=false.\n"
    "Name the exact player as it appears (the batter, or the pitcher for "
    "strikeouts). For a hits or strikeouts prop, report the numeric line. Be "
    "conservative: when unsure, is_player_prop=false. Respond ONLY through the "
    "interpret_prop tool."
)


class MLBPropLearner:
    """Learns a series' prop ticker format once via the LLM, then caches it."""

    def __init__(self, matcher=None, memory=None, budget=None,
                 config=None) -> None:
        self.matcher = matcher
        self.memory = memory
        self.budget = budget
        self.config = config or (getattr(matcher, "config", None))

    @property
    def _repo(self):
        return getattr(self.memory, "mlb_ticker_patterns", None)

    @property
    def enabled(self) -> bool:
        return (self.matcher is not None and getattr(self.matcher, "enabled",
                                                     False)
                and self._repo is not None)

    # ------------------------------------------------------------------
    def learn(self, market: dict) -> Optional[dict]:
        """Return prop metadata for ``market``, learning + persisting the
        series pattern via one LLM call when it's a brand-new series. Returns
        None for non-prop or when the LLM is unavailable/over budget."""
        repo = self._repo
        if repo is None:
            return None
        prefix = _series_prefix(market)
        if not prefix:
            return None

        cached = repo.get(prefix)
        if cached is not None:
            mtype = cached.get("market_type")
            if mtype in PLAYER_PROP_TYPES:
                return interpret(market, cached)
            return None  # known non-prop — never re-spend the LLM on it

        if not self.enabled:
            return None
        if self.budget is not None and not self.budget.can_spend():
            return None

        result = self._classify(market)
        if self.budget is not None:
            self.budget.record(
                cfg_get(self.config, "llm_est_cost_per_call_usd", 0.01))
        if result is None:
            return None

        threshold = cfg_get(self.config, "llm_match_confidence_threshold", 0.85)
        conf = float(result.get("confidence", 0.0) or 0.0)
        prop_type = result.get("prop_type")
        market_type = _PROP_TYPE_TO_MARKET.get(prop_type)
        player = (result.get("player_name") or "").strip()
        if (not result.get("is_player_prop") or market_type is None
                or not player or conf < threshold):
            # Cache the negative so this series is never sent to the LLM again.
            repo.upsert(prefix, NOT_A_PROP, {}, market.get("ticker", ""),
                        market.get("title", ""), conf, "llm")
            return None

        template = _infer_template(market, player, result.get("line"))
        repo.upsert(prefix, market_type, template, market.get("ticker", ""),
                    market.get("title", ""), conf, "llm")
        log.info("mlb prop learner: learned series %s -> %s (conf=%.2f)",
                 prefix, market_type, conf)

        meta: dict = {
            "market_type": market_type,
            "subject_player": player,
            "subject_player_name": player,
            "matched_by": "llm_learned",
            "series": prefix,
        }
        if market_type in _OVER_UNDER_MARKETS and result.get("line") is not None:
            try:
                meta["threshold"] = float(result["line"])
            except (TypeError, ValueError):
                pass
        opp = (result.get("opponent_team") or "").strip()
        if opp:
            meta["opponent_team"] = opp
        gd = (result.get("game_date") or "").strip()
        if gd:
            meta["game_date"] = gd
        return meta

    # ------------------------------------------------------------------
    def _classify(self, market: dict) -> Optional[dict]:
        max_tokens = cfg_get(self.config, "ai_max_tokens", 1000)
        user = (
            f"Ticker: {market.get('ticker') or market.get('market_id') or ''}\n"
            f"Title: {market.get('title', '')}\n"
            f"Subtitle: {field_value(market, 'subtitle')}")
        try:
            response, _ = self.matcher.llm.create(
                "discovery", max_tokens=max_tokens, system=_SYSTEM_PROMPT,
                tools=[INTERPRET_PROP_TOOL],
                tool_choice={"type": "tool", "name": "interpret_prop"},
                messages=[{"role": "user", "content": user}])
        except Exception as exc:  # noqa: BLE001 — degrade, never crash discovery
            log.warning("mlb prop learner: LLM interpret failed: %s", exc)
            return None
        for block in getattr(response, "content", []) or []:
            if getattr(block, "type", "") == "tool_use":
                data = block.input or {}
                return data if isinstance(data, dict) else None
        return None


def _series_prefix(market: dict) -> str:
    """The stable key a learned pattern is stored under: the Kalshi series
    ticker if present, else the ticker's prefix before the first dash."""
    series = (market.get("series_ticker") or "").strip()
    if series:
        return series.upper()
    ticker = (market.get("ticker") or market.get("market_id") or "").strip()
    return ticker.split("-")[0].upper() if ticker else ""


def _infer_template(market: dict, player: str, line) -> dict:
    """Build the deterministic extraction template by locating the AI-returned
    values in the raw market fields, so subsequent same-series markets parse
    without the LLM. Prefers 'verbatim' (a field that IS exactly the name)."""
    template: dict = {"player_field": "subtitle", "player_mode": "verbatim"}
    player_l = player.lower()
    for field in ("subtitle", "title"):
        val = field_value(market, field).strip()
        if not val:
            continue
        if val.lower() == player_l:
            template = {"player_field": field, "player_mode": "verbatim"}
            break
        if player_l in val.lower():
            template = {"player_field": field, "player_mode": "substring"}
    if line is not None:
        line_str = _trim_num(line)
        for field in ("subtitle", "title", "ticker"):
            if line_str and line_str in field_value(market, field):
                template["line_field"] = field
                break
    return template


def _trim_num(value) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return ""
    return str(int(f)) if f == int(f) else str(f)
