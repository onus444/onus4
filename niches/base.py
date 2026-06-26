"""Niche ABC — the primary plugin boundary of onus4.

A niche owns everything domain-specific: which markets it cares about, which
data sources it subscribes to, its feature engineering, and its quant model.
Adding a new niche = new folder implementing this ABC + registry entry.
No core edits, ever.
"""

from __future__ import annotations

import abc
from enum import Enum
from typing import Optional

from engine.outcome_labels import OutcomeLabels, default_outcome_labels
from engine.prediction import Prediction
from venues.base import Market


class MarketType(str, Enum):
    """Niche-agnostic vocabulary for the *shape* of a market — the dimension
    that drives how much the bot LEARNS per settlement (Sprint 10 §B).

    Classification is per-niche (a niche knows its series tickers), but the
    enum itself is shared so the prioritizer and the track-record analysis can
    reason about market shape without any niche-name branches. A third niche
    (mlb, ...) reuses these five rather than inventing its own: MLB head-to-head
    = HEAD_TO_HEAD, NL/AL pennant = LARGE_FIELD_WINNER, etc.
    """

    HEAD_TO_HEAD = "head_to_head"          # A vs B, one wins; prior ~0.50
    SMALL_FIELD_WINNER = "small_field"     # 1 of 3-8, prior 0.12-0.33
    LARGE_FIELD_WINNER = "large_field"     # 1 of 50+, prior < 0.02
    OVER_UNDER = "over_under"              # statistical threshold, prior ~0.50
    YES_NO_EVENT = "yes_no_event"          # binary event, prior varies
    DECLINED = "declined"                  # no model registered for this type


# How strongly each market type is preferred by the prioritizer. Head-to-head
# and over/under markets have ~0.50 priors, so each settlement teaches the most;
# large-field tournament winners settle YES so rarely they teach almost nothing.
# DECLINED is 0.0 — those markets are filtered out before scoring entirely.
#
# TODO(track-record-feedback): once each (niche, market_type) has >= 20 settled
# decisions, replace the static multiplier with the observed learning rate per
# market (1 / mean_brier_change_per_settlement).
MARKET_TYPE_PRIORITY_MULTIPLIER: dict[MarketType, float] = {
    MarketType.HEAD_TO_HEAD: 1.5,          # heavily prefer these
    MarketType.OVER_UNDER: 1.3,            # also 50/50 priors, good for learning
    MarketType.SMALL_FIELD_WINNER: 1.1,
    MarketType.YES_NO_EVENT: 1.0,
    MarketType.LARGE_FIELD_WINNER: 0.4,    # large fields rarely settle YES
    MarketType.DECLINED: 0.0,              # never prioritize declined markets
}


class QuantModel(abc.ABC):
    """Produces a probability for ONE specific market type within a niche.

    Single responsibility: given a market and its niche-extracted metadata,
    return a Prediction with an honest confidence breakdown. Owns its own
    required features, its own confidence inputs, and its own learning hook.

    Sprint 7 introduces this so per-market-type logic stops accreting as
    if/elif branches inside ``Niche.predict``: each market type is its own
    object, registered by ``market_type``, and adding a new one is a drop-in.
    """

    @property
    @abc.abstractmethod
    def model_name(self) -> str:
        """e.g. 'chess_tournament_winner_v2'. Versioned — bump when the
        algorithm changes, so calibration tables reset cleanly."""

    @property
    @abc.abstractmethod
    def market_type(self) -> str:
        """The exact metadata['market_type'] value this model handles."""

    @property
    @abc.abstractmethod
    def required_features(self) -> list[str]:
        """Feature names the model needs at full strength. Used by the
        confidence scorer."""

    @property
    @abc.abstractmethod
    def optional_features(self) -> list[str]:
        """Features that improve confidence when present."""

    @abc.abstractmethod
    def predict(self, market, metadata, context) -> "Prediction":
        """Always returns a Prediction (never None). Confidence honestly
        reflects how much of what we needed we actually had. The context dict
        carries the memory handle, data sources, and any niche-shared helpers
        like a PlayerResolver."""

    def update_from_outcome(self, prediction_record: dict, outcome_yes: bool,
                            context: dict) -> None:
        """Optional override. Called after a market settles. Models that want
        to learn (rolling ratings, recalibration) implement this. Default: no-op."""
        return


class Niche(abc.ABC):
    """One prediction-market domain (chess, cs2, ...)."""

    # Metadata key pairs that name the two participants a market is about. The
    # default ``subjects_of`` tries these in order, so a niche whose discovery
    # writes any of them needs no override.
    _SUBJECT_KEY_PAIRS = (("player_a", "player_b"),
                          ("team_a", "team_b"),
                          ("subject_a", "subject_b"))

    name: str = "abstract"
    # Data source names (see data_sources registry) this niche subscribes to.
    data_source_names: list[str] = []

    def __init__(self, config) -> None:
        self.config = config
        # Optional MarketMemory, injected by the orchestrator after build so
        # niches can read learnings/history at prediction time. None in
        # contexts without memory (backtests, unit tests) — always guard with
        # ``getattr(self, "memory", None)``.
        self.memory = None
        # Sprint 15: the data-normalization layer, injected by the orchestrator
        # after build (``{source_name: normalizer}``). Niches pass this into
        # their model context so models consume canonical shapes instead of raw
        # source dicts. Empty by default for contexts without it (unit tests);
        # always reach it via ``self.normalizers.get(name)``.
        self.normalizers: dict = {}

    @abc.abstractmethod
    def match_market(self, market: Market) -> bool:
        """True if this market belongs to this niche. Called on every market
        the venue lists; keep it cheap (string checks, no network)."""

    @abc.abstractmethod
    def predict(self, market: Market) -> Optional[Prediction]:
        """Produce a calibrated probability for the market's YES outcome,
        or None if the niche can't price this market (missing data, can't
        parse participants, etc.). Returning None is always safe — the
        orchestrator just skips the market."""

    @abc.abstractmethod
    def backtest(self, limit: int = 200) -> dict:
        """Run the quant model over historical data and return calibration
        metrics (brier, log_loss, n). Must be runnable offline; it's the
        honesty check on the model before any money — paper or real — is
        routed through it."""

    # ------------------------------------------------------------- prompts
    # Sprint 5 (Addendum A): each niche is its own analytical discipline. The
    # AI researcher is addressed as a DOMAIN EXPERT for the niche, not a generic
    # prediction-market analyst — CS2 analysis (map veto, HLTV ratings, LAN vs
    # online) and chess analysis (time control, RD, opening prep) are not
    # interchangeable. There is no central prompt registry: a new niche ships
    # its own prompt as part of its module.
    @property
    @abc.abstractmethod
    def researcher_system_prompt(self) -> str:
        """Niche-specific system prompt for the AI researcher. Defines the
        LLM's domain expertise, the features that predict outcomes in this
        niche, and the data sources it should look for."""

    @property
    @abc.abstractmethod
    def scope_definition(self) -> str:
        """Niche-specific in/out-of-scope statement used in the series
        classification prompt."""

    def data_freshness(self) -> float:
        """Unix timestamp of the freshest data this niche is operating on.
        Guardian halts the niche when this is too old. Default: now, which
        subclasses with real feeds should override."""
        import time
        return time.time()

    # ------------------------------------------------------- AI research tools
    # Sprint 14: a niche may expose EXTRA, domain-specific research tools to the
    # AI orchestrator beyond the generic ``fetch_data``/``web_search`` — e.g. MLB
    # offering get_weather_for_game / get_team_injuries. The orchestrator
    # registers whatever this returns and dispatches by tool name through a
    # registry; it NEVER branches on the niche name. Each entry maps a tool name
    # to ``{"definition": <Anthropic tool schema dict>, "handler":
    # callable(input_dict) -> JSON-safe result}``. Default: none.
    def research_tools(self) -> dict:
        """Extra AI research tools for this niche, keyed by tool name. Default
        empty — most niches use only the generic fetch_data/web_search tools."""
        return {}

    # ------------------------------------------------ time-driven notifications
    # A niche may have alerts that are driven by wall-clock time rather than by a
    # market scan — e.g. "an MLB game is starting in 45 minutes, here are the
    # props we identified for it". The orchestrator calls this once per scan for
    # each niche and posts every returned spec to the niche's Discord channel; it
    # never branches on the niche name. The niche owns its OWN dedup (a spec it
    # has already alerted must not be returned again), so the orchestrator stays a
    # dumb pump. Each spec is ``{"embed": <discord embed dict>, "priority":
    # <MessagePriority|None>}``. Default: none.
    def due_notifications(self, now: float) -> list[dict]:
        """Time-driven Discord notifications this niche wants posted on the
        current scan. Returns a list of ``{"embed", "priority"}`` specs (empty by
        default). Must be cheap and must not raise — the orchestrator treats any
        failure as 'no notifications'."""
        return []

    def due_repredictions(self, now: float) -> list[str]:
        """Market ids needing a fresh predict this scan after a material game-time
        signal change. Default: none. The orchestrator re-runs the full pipeline
        on each returned id; niches own dedup via persisted fingerprints."""
        return []

    def audit_heuristics(self, memory, ledger) -> list:
        """Niche-specific deterministic audit findings. Default: none. The audit
        sampler calls this without importing niche modules — each niche owns its
        integrity rules (e.g. MLB player/team/game alignment)."""
        return []

    @property
    def predictions_live(self) -> bool:
        """Whether this niche still writes fresh rows to the prediction ledger.
        Default True. A niche whose prediction pipeline is off (e.g. MLB in
        thesis-only mode, where the ledger is frozen) returns False so the
        auditor skips its stale predictions and judges it only by its
        ``audit_heuristics``. The niche owns this fact — the audit package never
        branches on niche identity."""
        return True

    def post_settlement_audit(self, market_id: str, outcome_yes: bool,
                              features: dict) -> None:
        """Hook fired once a market settles: compare what was priced (the
        prediction ``features``) against the resolved reality to catch systematic
        mis-association — e.g. an MLB prop whose subject never appeared in the
        box score of the game it was tied to. Default: no-op. Best-effort; the
        settlement path treats any failure as 'no audit'."""
        return None

    # --------------------------------------------------------- market type
    # Sprint 10 §B: each niche classifies its markets into the shared MarketType
    # vocabulary so the prioritizer can prefer the shapes that teach the most per
    # settlement (head-to-head, over/under) and decline the shapes it has no model
    # for. Classification is per-niche (it knows its series tickers); the enum is
    # shared. The prioritizer only ever calls ``niche.classify_market_type`` — it
    # never branches on the niche name itself.
    def classify_market_type(self, series_ticker: str, market) -> "MarketType":
        """Return the MarketType for a market. The base implementation reads the
        niche's extracted ``market_type``/``match_type`` metadata; niches with
        series-level knowledge override this for sharper, series-aware calls."""
        meta = self._market_metadata(market)
        mtype = str(meta.get("market_type") or meta.get("match_type") or "").lower()
        if mtype == "match_winner":
            return MarketType.HEAD_TO_HEAD
        if mtype in ("total_maps", "over_under"):
            return MarketType.OVER_UNDER
        if mtype == "tournament_winner":
            return MarketType.LARGE_FIELD_WINNER
        if mtype in ("map_winner",):
            return MarketType.DECLINED
        return MarketType.YES_NO_EVENT

    # ------------------------------------------------ standalone eligibility
    # When the quant abstains, the orchestrator may give the AI a "standalone"
    # (no-baseline) research pass. That is right for a well-formed but data-poor
    # market (e.g. an unresolved chess subject the AI can still research), but
    # WRONG for a market the niche cannot structurally parse — pricing it anyway
    # emits an unattributable probability on a row with no subject/market_type.
    # A niche overrides this to refuse standalone pricing on such markets.
    def should_standalone_price(self, market: Market) -> bool:
        """May the AI price ``market`` from scratch when the quant abstained?
        Default True. Return False for markets this niche could not parse
        (unknown market type, unresolved participants), so the pipeline skips
        them rather than publishing a number it cannot attribute."""
        return True

    # ------------------------------------------------- two-sided coherence
    # Some venues list both complementary YES sides of one underlying event as
    # separate markets (e.g. both teams of a single MLB game). Priced
    # independently, the AI layer can research them into divergent, incoherent
    # adjustments (one side nudged, its mirror left alone). A niche that knows
    # which markets are the two complementary sides of one event returns a
    # STABLE key shared by exactly those sides; the AI orchestrator then
    # researches the event ONCE and mirrors the adjustment (P and 1 - P) onto the
    # sibling, which keeps the two coherent and halves the LLM spend. The
    # orchestrator never branches on the niche name — it only consumes this key.
    def coherence_group(self, market: Market) -> Optional[str]:
        """Stable key shared by the two complementary YES sides of one event,
        or None when this market has no such sibling. All markets returning the
        same key MUST be mutually-exclusive complementary outcomes (their YES
        probabilities sum to 1). Default: no coherence grouping."""
        return None

    # ------------------------------------------------------- data richness
    # Sprint 6: the prioritizer asks the niche whether it can research a
    # market's subjects, rather than branching on the niche name itself
    # (Addendum D). A niche owns its own data-coverage check; the prioritizer
    # only consumes the resulting [0,1] score.
    def data_richness_for(self, market) -> float:
        """How well can this niche research ``market``? In [0,1]:
        both subjects covered → 1.0, one → 0.6, neither resolvable → 0.1.
        The base implementation resolves subjects from metadata and asks
        ``_subject_covered`` for each; niches with a concrete coverage check
        (a data-source listing, a cache) override ``_subject_covered``."""
        a, b = self.subjects_of(market)
        a_ok = bool(a) and self._subject_covered(a)
        b_ok = bool(b) and self._subject_covered(b)
        if a_ok and b_ok:
            return 1.0
        if a_ok or b_ok:
            return 0.6
        return 0.1

    def subjects_of(self, market) -> tuple[Optional[str], Optional[str]]:
        """The two primary participants the market is about, from metadata.
        Default tries the common subject-key pairs; override for exotic schemas."""
        meta = self._market_metadata(market)
        for a_key, b_key in self._SUBJECT_KEY_PAIRS:
            a, b = meta.get(a_key), meta.get(b_key)
            if a or b:
                return a, b
        return None, None

    # ----------------------------------------------------- outcome labels
    # A niche owns what YES/NO MEAN for its markets so every human-facing
    # surface (Discord, dashboard) can name the side instead of showing a bare
    # "NO" next to a generic matchup title. The renderers never branch on the
    # niche name — they consume the OutcomeLabels this returns.
    def outcome_labels(self, market) -> OutcomeLabels:
        """Plain-language meaning of this market's YES/NO sides, from a venue
        Market or DiscoveredMarket. Delegates to the metadata-only form so
        callers holding a raw metadata dict (e.g. settlement) share one path."""
        return self.outcome_labels_from_metadata(self._market_metadata(market))

    def outcome_labels_from_metadata(self, meta: dict) -> OutcomeLabels:
        """Outcome labels from a metadata dict. Base implementation names the
        YES side from the first subject key pair; niches override for canonical
        names and market-shape-specific phrasing (series vs game, over/under)."""
        subject_a = None
        for a_key, _ in self._SUBJECT_KEY_PAIRS:
            if meta.get(a_key):
                subject_a = meta.get(a_key)
                break
        return default_outcome_labels(subject_a)

    # ------------------------------------------------ canonical subject keys
    # Memory (per-subject ratings, calibration history, batch learnings) keys
    # off the subject string. A niche may store a market's subjects under more
    # than one form (Kalshi short code "CHC" vs canonical "Chicago Cubs"); this
    # is the single place that says what those canonical forms are, so the
    # subject-keyed stores can be unified. Default: the raw subjects_of values.
    def canonical_subjects(self, meta: dict) -> list[str]:
        """All subject identity strings this market should be remembered under,
        most-canonical first. The base returns the raw metadata subjects; niches
        override to add a canonical name so memory written under either form is
        cross-referenceable. Empty list for subject-less markets (over/under)."""
        out: list[str] = []
        for a_key, b_key in self._SUBJECT_KEY_PAIRS:
            for v in (meta.get(a_key), meta.get(b_key)):
                if v and str(v) not in out:
                    out.append(str(v))
            if out:
                break
        return out

    def _subject_covered(self, subject) -> bool:
        """Whether a data source can cover ``subject``. Default: a named subject
        is assumed coverable (public feeds). Niches with a real listing/cache
        override this with an actual check."""
        return bool(subject)

    @staticmethod
    def _market_metadata(market) -> dict:
        """Extract a metadata dict from either a DiscoveredMarket (``.metadata``)
        or a venue Market (``.raw['metadata']``)."""
        meta = getattr(market, "metadata", None)
        if isinstance(meta, dict):
            return meta
        raw = getattr(market, "raw", {}) or {}
        return raw.get("metadata", {}) if isinstance(raw, dict) else {}
