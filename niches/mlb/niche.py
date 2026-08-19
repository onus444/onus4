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
from niches.mlb.labels import PLAYER_PROP_TYPES
from niches.mlb.labels import canonical_subjects as mlb_canonical_subjects
from niches.mlb.labels import outcome_labels_from_metadata as mlb_outcome_labels
from engine.prediction import Prediction
from niches.base import MarketType, Niche, QuantModel
from niches.mlb.config import MLBConfig
from niches.mlb.lineup import is_scratched
from niches.mlb.matchup import build_matchup_patch
from niches.mlb.prop_consensus import MLBPropConsensus
from niches.mlb.prop_enrichment import build_prop_enrichment_patch
from niches.mlb.prop_game import resolve_prop_game
from niches.mlb.reprice import check_and_queue_repredicts
from niches.mlb.audit_checks import mlb_audit_heuristics
from niches.mlb.calibration import blend_weight_overrides as mlb_blend_weight_overrides
from niches.mlb.discovery import MLBDiscovery
from niches.mlb.game_book import build_game_book
from niches.mlb.game_schedule import due_deliveries
from niches.mlb.live_board import build_live_board
from niches.mlb.market_matcher import match_markets
from niches.mlb.thesis import generate_theses
from niches.mlb.models.pitcher_outs import MLBPitcherOutsModel
from niches.mlb.models.pitcher_strikeouts import MLBPitcherStrikeoutsModel
from niches.mlb.models.player_hits import MLBPlayerHitsModel
from niches.mlb.models.player_hits_runs_rbis import MLBPlayerHitsRunsRBIsModel
from niches.mlb.models.player_home_run import MLBPlayerHomeRunModel
from niches.mlb.models.player_stolen_bases import MLBPlayerStolenBasesModel
from niches.mlb.models.player_total_bases import MLBPlayerTotalBasesModel
from niches.mlb.models.player_walks import MLBPlayerWalksModel
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.researcher_prompt import MLB_RESEARCHER_SYSTEM_PROMPT
from niches.mlb.settlement_audit import run_settlement_audit
from niches.mlb.slate import MLBSlate
from niches.mlb.team_resolver import MLBTeamResolver
from niches.mlb.validation import build_validation_patch
from venues.base import Market

log = logging.getLogger(__name__)

MLB_SCOPE = (
    "Major League Baseball single-game PLAYER PROP outcomes only, quoted as "
    "'at least N' (Kalshi 'N+'): a starting pitcher's strikeouts, a batter's "
    "hits, a batter's home runs, a batter's total bases, and a batter's "
    "hits+runs+RBIs. Excludes game/series/match winners, run totals, spreads, "
    "first-5-innings and other team markets, season-long leader/award/futures "
    "markets, all other sports and leagues (NFL, NBA, NHL, soccer), and other "
    "baseball leagues (NPB, KBO, college)."
)

# market_type (from the ticker parser / prop learner) → registered model key.
# Player props only — game/team markets are intentionally unmapped so the niche
# abstains on them (it no longer discovers or bets on who wins a game).
_TYPE_TO_MODEL = {
    "player_home_run": "player_home_run",
    "player_hits": "player_hits",
    "player_strikeouts": "player_strikeouts",
    "player_pitcher_outs": "player_pitcher_outs",
    "player_total_bases": "player_total_bases",
    "player_stolen_bases": "player_stolen_bases",
    "player_hits_runs_rbis": "player_hits_runs_rbis",
    "player_walks": "player_walks",
}

# Every modeled market names a single player; game association is best-effort.
_PLAYER_PROP_TYPES = PLAYER_PROP_TYPES


class MLBNiche(Niche):
    name = "mlb"
    data_source_names = ["mlb_stats_api"]

    def __init__(self, config) -> None:
        super().__init__(config)
        self.mlb_cfg = MLBConfig()
        self._last_data_at = 0.0
        # Models read their collaborators from the predict context (built once
        # ``memory`` is injected); constructing them with None keeps the registry
        # cheap and the data handles in one place. Player props only — adding a
        # new prop type (total bases, hits+runs+RBIs, ...) is one model class and
        # one entry here plus its market_type in _TYPE_TO_MODEL.
        self.models: dict[str, QuantModel] = {
            "player_home_run": MLBPlayerHomeRunModel(),
            "player_hits": MLBPlayerHitsModel(),
            "player_strikeouts": MLBPitcherStrikeoutsModel(),
            "player_pitcher_outs": MLBPitcherOutsModel(),
            "player_total_bases": MLBPlayerTotalBasesModel(),
            "player_stolen_bases": MLBPlayerStolenBasesModel(),
            "player_hits_runs_rbis": MLBPlayerHitsRunsRBIsModel(),
            "player_walks": MLBPlayerWalksModel(),
        }
        self._team_resolver: MLBTeamResolver | None = None
        self._discovery = MLBDiscovery()
        self._research_tools: MLBResearchTools | None = None
        # One-shot guard so the shared Statcast leaderboards are warmed on the
        # first scan of a session (hot data by the delivery window), not re-warmed
        # every scan — the disk/memo cache carries them after that.
        self._statcast_warmed = False

    @property
    def researcher_system_prompt(self) -> str:
        return MLB_RESEARCHER_SYSTEM_PROMPT

    def research_tools(self) -> dict:
        """Sprint 14: expose MLB enrichment tools (schedule, weather, injuries,
        splits, advanced pitcher stats, confirmed lineup) to the AI researcher.
        The orchestrator registers and dispatches these generically — see
        niches/mlb/research_tools.py."""
        if self._research_tools is None:
            self._research_tools = MLBResearchTools(
                self._resolver(), normalizers=self.normalizers,
                player_repo=getattr(self.memory, "mlb_players", None))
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

    def should_standalone_price(self, market: Market) -> bool:
        """MLB never prices a market from scratch with the AI. Every MLB price
        must be a data-backed quant baseline (season rates, lineup, matchup); the
        AI's job is to sanity-check and explain that baseline, never to invent a
        probability. So when the quant abstains — no resolved player, a game not
        yet in its pregame window, or missing data — the right move is to SKIP,
        not to burn a from-scratch AI research pass. Returning False here is what
        stops the overnight/standalone call burn on the day's not-yet-actionable
        props: an abstention means 'nothing to do here yet', not 'ask the AI'."""
        return False

    def coherence_group(self, market: Market) -> Optional[str]:
        """Player props are independent single-player markets, not complementary
        two-sided game pairs, so there is nothing to mirror — each is researched
        on its own. Returning None disables game-sibling mirroring for MLB (the
        old match_winner coherence path is gone)."""
        return None

    def classify_market_type(self, series_ticker: str, market) -> MarketType:
        """MLB market shape (Sprint 10 §B) — delegated to the discovery's
        series-aware classifier so the prioritizer prefers the high-learning
        head-to-head and over/under shapes."""
        s = series_ticker or str(getattr(market, "market_id", "") or "")
        return self._discovery.classify_market_type(s, market)

    def predict(self, market: Market) -> Optional[Prediction]:
        """Price a single-game player prop. Pure routing + day-of focus: find the
        player's scheduled game, gate on its live/pregame state (we only price
        the day's handful of games, not far-future slates), enrich the metadata
        with opposing-side matchup facts, then dispatch to the prop model. The
        Poisson math lives in ``niches/mlb/models/``. Unmapped market types
        (game/series winners, totals) abstain — the niche no longer bets them."""
        meta = self._market_metadata(market)
        market_type = meta.get("market_type") or "unknown"
        model_key = _TYPE_TO_MODEL.get(market_type)
        if model_key is None:
            log.info("mlb: no model for market_type %r (%s) — abstaining",
                     market_type, market.market_id)
            return None

        ctx = self._build_context()
        slate = ctx["mlb_slate"]
        # Best-effort: associate the prop to today's game (opponent, venue,
        # opposing starter) and gate on the game's state. A prop with no
        # resolvable game today is either far-future or off-slate — skip it
        # rather than re-price a stale season-rate estimate every cycle.
        game, patch = resolve_prop_game(meta, slate, ctx)
        if game is None:
            if cfg_get(self.config, "mlb_require_slate_game", True):
                log.info("mlb: no slate game for %s (%s) — skipping",
                         market.market_id, meta.get("subject_player_name")
                         or meta.get("subject_player"))
                return None
        else:
            if (cfg_get(self.config, "mlb_only_actionable_games", True)
                    and not slate.is_actionable(game)):
                log.info("mlb: %s game not yet actionable (state=%s) — skipping",
                         market.market_id, slate.game_state(game))
                return None
            meta = {**meta, **patch}
            # Opposing-side facts (opp starter HR9/K9, park, opponent lineup K%).
            meta = {**meta, **build_matchup_patch(meta, ctx)}
            # Game-time enrichment (lineup PA, platoon, workload, rolling, Statcast,
            # umpire). Scratch veto fires before the model runs.
            meta = {**meta, **build_prop_enrichment_patch(game, meta, ctx)}
            if is_scratched(meta):
                log.info("mlb: %s scratched (%s) — abstaining",
                         market.market_id, meta.get("scratch_reason"))
                return None
            # Compute the integrity stamp ONCE against the fully-enriched meta and
            # reuse it for both the model context and the prediction features.
            # (Previously this ran twice — once here and again post-predict — the
            # second pass needlessly recomputing the same enrichment_present /
            # validation_flags over a meta that already carried them.)
            vpatch = build_validation_patch(game, meta, slate)
            meta = {**meta, **vpatch}

        model = self.models[model_key]
        try:
            prediction = model.predict(market, meta, ctx)
        except Exception:  # noqa: BLE001 — one bad market ≠ stop the scan
            log.exception("mlb: model %s crashed on %s",
                          model.model_name, market.market_id)
            return None
        self._last_data_at = time.time()
        if prediction is not None:
            if game is not None:
                prediction.features = {**(prediction.features or {}), **vpatch}
            if ctx.get("data_sources_consulted"):
                prediction.data_sources_consulted = ctx["data_sources_consulted"]
        return prediction

    # ------------------------------------------------ time-driven notifications
    # system_state keys: the dashboard live board the niche publishes each scan,
    # and the persisted set of games already alerted (survives restarts).
    _LIVE_BOARD_KEY = "mlb_live_board"
    _ALERT_STATE_KEY = "mlb_game_alerts"
    _GAME_THESES_KEY = "mlb_game_theses"        # cached angles per upcoming pk
    _THESIS_WINRATES_KEY = "mlb_thesis_winrates"  # settled per-type win-rates
    _THESIS_ROI_KEY = "mlb_thesis_roi"            # settled per-type realized ROI
    _THESIS_CALIBRATION_KEY = "mlb_thesis_calibration"  # model P vs realized
    _GAME_PREVIEWS_KEY = "mlb_game_previews"    # light early reads, keyed by pk
    _ANGLE_METRICS_KEY = "mlb_angle_metrics"    # per-scan angle throughput
    _CLV_STATE_KEY = "mlb_clv_graded"           # once-daily closing-line dedup

    def due_notifications(self, now: float) -> list[dict]:
        """Once per scan: (1) publish today's live board (games + identified
        props) to system_state for the dashboard, and (2) emit a 'first pitch
        soon' alert ~lead minutes before each game starts and a 'now live' alert
        when it begins, each listing the props the system identified. Dedup is
        persisted so a game alerts once even across restarts. Best-effort —
        never raises (the orchestrator treats a throw as 'no notifications')."""
        if self.memory is None:
            return []
        try:
            ctx = self._build_context()
            slate = ctx.get("mlb_slate")
            if slate is None:
                return []
            # Warm the shared Statcast leaderboards once per session so the first
            # angle build hits hot data instead of a cold scrape / open circuit —
            # the primary cause of 'angles built on thin enrichment' at wake-up.
            self._warm_statcast_once(ctx)
            # Light 'early read' per game — built once when the bot wakes so the
            # board is informative hours before first pitch (the thesis supersedes
            # it in the ~60-min window). Built BEFORE the board so it attaches.
            self._refresh_game_previews(slate, ctx)
            # The product: build + cache each coming-up game's angles the moment it
            # enters the delivery window, so the dashboard shows them for every
            # upcoming game regardless of the one-time Discord push — and a fresh
            # mid-day start immediately backfills the games already in the window.
            # Built BEFORE the board so it attaches the freshly-cached theses.
            self._refresh_game_theses(slate, ctx, now)
            followed = self.memory.get_followed_markets("mlb")
            board = build_live_board(slate, followed, ctx, now_fn=lambda: now)
            try:
                self.memory.system.set_system_state(self._LIVE_BOARD_KEY, board)
            except Exception:  # noqa: BLE001 — board publish is best-effort
                log.exception("mlb: failed to publish live board")
            # Publish per-scan angle throughput so an empty/degraded cycle is
            # visible (an angle-mode niche makes angles, not predictions — so
            # 'N angles across M in-window games' is its health number, not the
            # meaningless 'zero predictions'). Before the feed snapshot so it can
            # ride along.
            self._publish_angle_metrics(slate, now)
            # Refresh the versioned output_feed snapshot (the ONLY surface a
            # consumer product reads) from the board just assembled. Best-effort
            # inside — a feed hiccup never touches the scan.
            from output_feed import publish_feed_snapshot
            publish_feed_snapshot(
                self.memory, board=board,
                scan_interval_seconds=cfg_get(self.config,
                                              "scan_interval_seconds", None))
            # Operational game alerts (slate preview / props-ready / now-live)
            # unless the channel is repurposed to marketing-only.
            specs = ([] if cfg_get(self.config, "mlb_discord_marketing_only",
                                   True)
                     else self._game_start_alerts(board, now))
            specs = specs + self._due_marketing(now)
            # The weekly self-audit (factor scorecard + worst misses) for the
            # SYSTEM channel — operator-facing, never the marketing channel.
            from props_core.autopsy import due_autopsy
            specs.extend(due_autopsy(self.memory, self.config, now,
                                     sport="mlb"))
            # The hard firm-up cutoff (store-driven): void every still-unfirmed
            # early read whose game is at/after first_pitch − cutoff, so nothing
            # preliminary/unpriced survives to tip and nothing unfirmed is graded.
            from props_core.firm_up_sweep import run_firm_up_sweep
            run_firm_up_sweep(self.memory, self.config, now, sport="mlb")
            return specs
        except Exception:  # noqa: BLE001 — notifications are best-effort
            log.exception("mlb: due_notifications failed")
            return []

    def _due_marketing(self, now: float) -> list[dict]:
        """The daily marketing batch + settled receipts as Discord specs, plus an
        ON-DEMAND batch whenever the feed's ``/marketing/run`` link left a trigger
        (consumed here so it fires exactly once). Best-effort; a failure never
        blocks the scan or the operational alerts."""
        specs: list[dict] = []
        try:
            from niches.mlb.marketing import due_marketing
            specs = due_marketing(self.memory, self.config, now)
        except Exception:  # noqa: BLE001 — marketing is best-effort
            log.exception("mlb: due_marketing failed")
        try:
            from output_feed.signals import consume_marketing_run
            if consume_marketing_run():
                from niches.mlb.marketing import run_now
                specs = specs + run_now(self.memory, self.config, now)
        except Exception:  # noqa: BLE001 — on-demand is best-effort
            log.exception("mlb: on-demand marketing failed")
        return specs

    def due_repredictions(self, now: float) -> list[str]:
        """Followed market ids that need a fresh predict after a material game-time
        signal change (lineup post, scratch, weather, umpire). Called once per scan
        after pricing; the orchestrator re-runs the full pipeline on each id."""
        if self.memory is None:
            return []
        try:
            ctx = self._build_context()
            slate = ctx.get("mlb_slate")
            followed = self.memory.get_followed_markets("mlb")
            return check_and_queue_repredicts(
                self.memory, slate, followed, ctx, self.config)
        except Exception:  # noqa: BLE001 — reprice queue is best-effort
            log.exception("mlb: due_repredictions failed")
            return []

    def audit_heuristics(self, memory, ledger) -> list:
        """MLB angle-quality checks for the auditor (calibration, accuracy, data
        completeness). The legacy Kalshi-prediction checks run only when that
        pipeline is enabled — passing config lets the heuristics decide."""
        return mlb_audit_heuristics(memory, ledger, self.config)

    @property
    def predictions_live(self) -> bool:
        """The prediction ledger only fills while the Kalshi pipeline runs. In the
        default thesis-only mode it's frozen, so its rows are stale — the auditor
        should judge MLB by its angles (``audit_heuristics``), not by old
        predictions. True only when that pipeline is explicitly enabled."""
        return bool(cfg_get(self.config, "kalshi_pipeline_enabled", False))

    def post_settlement_audit(self, market_id: str, outcome_yes: bool,
                              features: dict) -> None:
        """Verify the settled prop's subject actually appeared in the box score
        of the game it was priced against; persist any mis-association for the
        auditor. Best-effort — never breaks settlement."""
        if self.memory is None:
            return None
        try:
            run_settlement_audit(market_id, outcome_yes, features or {},
                                  self.memory, get_source("mlb_stats_api"))
        except Exception:  # noqa: BLE001 — settlement audit is best-effort
            log.exception("mlb: post_settlement_audit failed for %s", market_id)
        return None

    def _game_start_alerts(self, board: dict, now: float) -> list[dict]:
        """Delegate Discord delivery timing + dedup to ``game_schedule`` (daily
        slate preview + per-game angles card ~1h out + props-ready card when
        Kalshi is on + now-live card) and persist the de-dup state it returns. The
        angles CONTENT lives on the board (built + cached by ``_refresh_game_
        theses``); this layer only renders + times the one-time push."""
        from core.timefmt import now_utc, to_central
        today_ct = to_central(now_utc()).date().isoformat()
        raw = self.memory.system.get_system_state(self._ALERT_STATE_KEY)
        prev_state = dict(raw) if isinstance(raw, dict) else {}
        specs, new_state = due_deliveries(
            board, now, self.config, prev_state, today_ct)
        if new_state != prev_state:
            self.memory.system.set_system_state(self._ALERT_STATE_KEY, new_state)
        return specs

    def _build_thesis(self, game: dict, ctx: dict, minutes_out: float):
        """Resolve a coming-up game and classify its angles into a ``ThesisBuild``
        (ready / pending / empty + reason). Resolves the cast once (game_book),
        drives the prop models into per-player back/fade leans (tilted by each
        type's proven win-rate), folds in the listed Kalshi markets as a bonus ref
        when that pipeline is on, then hands the cards + the cast's lineup state to
        the pure classifier — so "are these angles final, and what do we say?"
        lives in thesis_build, not here. Best-effort throughout; an unresolved cast
        surfaces as a pending/empty verdict, never an exception."""
        from niches.mlb.staking import attach_staking
        from niches.mlb.thesis_build import classify_build
        from niches.mlb.thesis_calibration import apply_shift
        book = build_game_book(game, ctx)
        shifts = ctx.get("mlb_thesis_prob_shifts") or {}
        theses = generate_theses(
            book, self.models, ctx,
            reliability_fn=self._thesis_reliability,
            enrich_fn=lambda meta: self._enrich_angle_meta(game, meta, ctx),
            prob_adjust_fn=lambda mt, p: apply_shift(p, mt, shifts),
            baselines=ctx.get("mlb_thesis_baselines"))
        # Price each angle against the market → edge, EV, Kelly stake (no-op until
        # a consensus line is available, e.g. the Odds API key is set).
        attach_staking(theses, ctx, self.config)
        refs = []
        if cfg_get(self.config, "kalshi_pipeline_enabled", False):
            refs = [{"market_id": p.get("market_id"), "player": p.get("player"),
                     "market_type": p.get("market_type"), "line": p.get("line"),
                     "kalshi_url": p.get("kalshi_url")}
                    for p in (game.get("props") or [])]
        cards = [m.to_dict() for m in match_markets(theses, refs)]
        # The hard pre-publish gate: an angle that fails a correctness check
        # (scratched subject, unmatched game, unresolved player, finaled game,
        # unplaceable prop type) never reaches the cached board / feed. This is
        # the single choke point every published surface flows through.
        cards = self._gate_cards(cards)
        # Stamp each surviving angle with its type's structural-predictability
        # tier so the board / feed can downweight low-predictability types.
        from bet_priority import stamp_predictability
        stamp_predictability(cards, ctx.get("mlb_bet_priority"))
        # Grade every angle (prime / solid / pass) from its post-shrink pricing
        # + its side's settled record — the one verdict the shop window filters
        # by (prime = the cream; pass = published for honesty, never featured).
        from niches.mlb.angle_grade import stamp_grades
        stamp_grades(cards, ctx.get("mlb_side_track"))
        # Honest odds for the shop window: the calibrated win %, fair/book
        # American prices, and the one-line plain-English call (priced cards
        # only; unpriced cards keep the current rendering).
        from niches.mlb.odds_display import stamp_display
        stamp_display(cards)
        # The pick'em lens (Chalkboard / PrizePicks / Underdog): grade each angle
        # as a fixed-multiplier LEG by how likely our side is to hit — the same
        # honest probability, judged for a pick'em app instead of a book price.
        from niches.mlb.pickem_grade import stamp_pickem
        stamp_pickem(cards, ctx.get("mlb_side_track"))
        starters = tuple(n for n in (book.away_starter.name,
                                     book.home_starter.name) if n)
        return classify_build(
            cards, lineups_confirmed=bool(book.lineups_confirmed),
            minutes_out=minutes_out,
            final_attempt_minutes=cfg_get(
                self.config, "mlb_thesis_final_attempt_minutes", 20),
            starters=starters)

    def _gate_cards(self, cards: list[dict]) -> list[dict]:
        """Split the built cards into publishable vs disqualified, persisting
        every rejection with its reason (the honest 'N angles suppressed'
        counter). Advisory flags (thin enrichment, unposted lineup) pass through
        — they downgrade confidence, not publication. Never raises."""
        from niches.mlb.validation import angle_publishable, prop_type_offered
        offered = self._offered_prop_markets()
        kept: list[dict] = []
        for card in cards:
            ok, reason = angle_publishable(card.get("evidence") or {})
            if ok and not prop_type_offered(card.get("market_type"), offered):
                ok, reason = False, "prop_type_not_offered"
            if ok:
                kept.append(card)
            else:
                log.info("mlb: gate suppressed %s %s angle (%s)",
                         card.get("player"), card.get("market_type"), reason)
                self._record_rejection(card, reason)
        return kept

    def _offered_prop_markets(self) -> set:
        """The Odds-API market keys the tracked books are known to list: the
        credit-capped request set plus the curated known-offered list."""
        configured = cfg_get(
            self.config, "the_odds_api_player_prop_markets", []) or []
        known = cfg_get(
            self.config, "the_odds_api_known_offered_markets", []) or []
        return {str(m) for m in (*configured, *known)}

    def _record_rejection(self, card: dict, reason: str) -> None:
        """Durably log one gate-suppressed angle. Best-effort — a logging
        failure never blocks the rest of the build."""
        repo = getattr(self.memory, "mlb_thesis", None) if self.memory else None
        if repo is None:
            return
        from core.timefmt import now_utc, to_central
        try:
            repo.record_rejection(
                card, reason, date_ct=to_central(now_utc()).date().isoformat())
        except Exception:  # noqa: BLE001 — the gate must never crash the build
            log.exception("mlb: rejection record failed")

    def _enrich_angle_meta(self, game: dict, meta: dict, ctx: dict):
        """Fold the full game-time enrichment into an angle's meta so it is priced
        on the SAME rich data the prediction path uses — the opposing-side matchup,
        lineup PA, platoon, workload, rolling form, Statcast, pitch mix, umpire —
        then stamp the validation/enrichment-presence record. Returns None when the
        player is scratched / not in the confirmed lineup (no angle for them).
        Best-effort: any enrichment failure degrades to the season-rate meta, never
        a crash, so an angle is still made."""
        try:
            patched = {**meta, **build_matchup_patch(meta, ctx)}
            patched = {**patched,
                       **build_prop_enrichment_patch(game, patched, ctx)}
            if is_scratched(patched):
                return None
            patched = {**patched,
                       **build_validation_patch(game, patched,
                                                ctx.get("mlb_slate"))}
            return patched
        except Exception:  # noqa: BLE001 — enrichment is best-effort
            log.exception("mlb: angle enrichment failed for %s",
                          meta.get("subject_player_name"))
            return meta

    def _thesis_reliability(self, market_type: str, side: str):
        """A thesis type's realized ROI for the generator's conviction tilt (the
        money signal — a +EV longshot lifts, a -EV bucket fades), or None when the
        store isn't wired."""
        repo = getattr(self.memory, "mlb_thesis", None)
        return repo.roi_reliability(market_type, side) if repo else None

    def _thesis_prob_shifts(self) -> dict:
        """Learned per-type probability corrections from settled angles (holdout-
        gated, bounded). ``{}`` until enough have settled, so early angles are
        untouched. Best-effort — a failure means no correction, never a crash."""
        repo = getattr(self.memory, "mlb_thesis", None)
        if repo is None:
            return {}
        try:
            from niches.mlb.thesis_calibration import learn_shifts
            return learn_shifts(repo.settled_sample(limit=600))
        except Exception:  # noqa: BLE001 — calibration is best-effort
            log.exception("mlb: thesis calibration failed")
            return {}

    def _side_track(self) -> dict:
        """Per-(type, side) settled ROI + CLV — the market-shrink trust table,
        assembled once per scan. ``{}`` until angles settle (pricing then shrinks
        fully to the unproven, market-heavy prior). Best-effort."""
        repo = getattr(self.memory, "mlb_thesis", None)
        if repo is None:
            return {}
        try:
            from niches.mlb.market_shrink import side_track
            return side_track(repo.type_roi(), repo.side_clv())
        except Exception:  # noqa: BLE001 — trust table is best-effort
            log.exception("mlb: side track build failed")
            return {}

    def _team_injury_index(self) -> dict:
        """The team-keyed injury index for the opponent-side read. Best-effort;
        {} degrades every consumer to 'no opponent signal'."""
        try:
            from data_sources import get_source
            from niches.mlb.availability import build_team_injury_index
            return build_team_injury_index(
                {"espn_api": get_source("espn_api")})
        except Exception:  # noqa: BLE001
            log.exception("mlb: team injury index failed")
            return {}

    def _publish_angle_metrics(self, slate, now: float) -> None:
        """Snapshot per-scan angle throughput to system_state for the dashboard +
        feed. Best-effort — an observability write never affects the scan."""
        try:
            from niches.mlb.angle_metrics import compute_angle_metrics
            from niches.mlb.game_schedule import in_delivery_window
            from niches.mlb.slate import FINAL
            from core.timefmt import now_utc, to_central
            lead_min = cfg_get(self.config, "mlb_game_alert_lead_minutes", 60)
            in_window = 0
            for g in (slate.games() if slate else []):
                try:
                    if slate.game_state(g) == FINAL:
                        continue
                    if in_delivery_window(g.get("game_datetime"), now, lead_min):
                        in_window += 1
                except Exception:  # noqa: BLE001 — one game ≠ skip the count
                    continue
            raw = self.memory.system.get_system_state(self._GAME_THESES_KEY)
            store = dict(raw) if isinstance(raw, dict) else {}
            repo = getattr(self.memory, "mlb_thesis", None)
            feed = getattr(self.memory, "output_feed", None)
            date_ct = to_central(now_utc()).date().isoformat()
            metrics = compute_angle_metrics(
                store, games_in_window=in_window,
                published_today=(len(feed.angles_for_date(date_ct))
                                 if feed else 0),
                rejection_counts=(repo.rejection_counts() if repo else {}),
                recent_angles=(repo.recent_angles(limit=200) if repo else []),
                updated_at=now)
            if metrics.get("empty_cycle"):
                log.warning("mlb: empty angle cycle — %d in-window games, 0 "
                            "angles built", in_window)
            self.memory.system.set_system_state(self._ANGLE_METRICS_KEY, metrics)
        except Exception:  # noqa: BLE001 — metrics are best-effort
            log.exception("mlb: publish_angle_metrics failed")

    def _warm_statcast_once(self, ctx: dict) -> None:
        """Pre-fetch the shared Statcast leaderboards on the first scan of a
        session so angle enrichment isn't thin at wake-up. Best-effort and
        one-shot — the source's disk/memo cache carries the boards afterward."""
        if self._statcast_warmed:
            return
        self._statcast_warmed = True   # set first: a dead warm shouldn't retry-storm
        src = ctx.get("pybaseball_source")
        if src is None or not hasattr(src, "warm_leaderboards"):
            return
        try:
            loaded = src.warm_leaderboards()
            log.info("mlb: warmed Statcast leaderboards %s", loaded)
        except Exception:  # noqa: BLE001 — warming is best-effort
            log.exception("mlb: Statcast warm failed")

    def _bet_priority_scores(self) -> dict:
        """Per-type predictability scores: structural priors, tilted toward the
        realized per-type ROI + calibration once a type has settled angles.
        Best-effort — pure structural priors when the store isn't wired, empty
        (angles simply unstamped) on failure."""
        from bet_priority import score_bet_types
        repo = getattr(self.memory, "mlb_thesis", None)
        try:
            if repo is None:
                return score_bet_types()
            return score_bet_types(roi_rows=repo.type_roi(),
                                   calibration_rows=repo.type_calibration())
        except Exception:  # noqa: BLE001 — the tier is decoration, never fatal
            log.exception("mlb: bet priority scoring failed")
            return {}

    def _injury_index(self) -> dict:
        """Today's name->injury-status index from ESPN, or {} when unavailable.
        Built once per scan; ESPN's own caching dedupes the per-team fetches."""
        try:
            from niches.mlb.availability import build_injury_index
            return build_injury_index({"espn_api": get_source("espn_api")})
        except Exception:  # noqa: BLE001 — availability is best-effort
            log.exception("mlb: injury index build failed")
            return {}

    def _thesis_baselines(self) -> dict:
        """Per-type baselines re-grounded in settled event rates (shrunk toward
        the v1 defaults). ``{}`` until enough have settled. Best-effort."""
        repo = getattr(self.memory, "mlb_thesis", None)
        if repo is None:
            return {}
        try:
            from niches.mlb.thesis import DEFAULT_SPECS
            from niches.mlb.thesis_baselines import learn_baselines
            defaults = {s.market_type: s.baseline for s in DEFAULT_SPECS}
            return learn_baselines(repo.settled_sample(limit=600), defaults)
        except Exception:  # noqa: BLE001 — baseline learning is best-effort
            log.exception("mlb: thesis baseline learning failed")
            return {}

    def _record_theses(self, cards: list[dict]) -> None:
        """Persist each delivered thesis to the ledger (pending outcome), stamped
        with the CT date. Idempotent per game+player+type — re-delivery is a
        no-op. Best-effort; recording never blocks the card."""
        repo = getattr(self.memory, "mlb_thesis", None)
        if repo is None:
            return
        from core.timefmt import now_utc, to_central
        date_ct = to_central(now_utc()).date().isoformat()
        for card in cards:
            try:
                repo.record({**card, "date_ct": date_ct})
            except Exception:  # noqa: BLE001 — one bad row ≠ skip the rest
                log.exception("mlb: thesis ledger record failed")

    def _refresh_game_previews(self, slate, ctx: dict) -> None:
        """Ensure every not-yet-final game on today's slate has a light early read
        cached (keyed by pk). Built once per game — already-cached games are
        skipped, so this is cheap after the first wake. Best-effort."""
        from niches.mlb.game_preview import build_game_preview
        from niches.mlb.slate import FINAL
        try:
            games = slate.games()
        except Exception:  # noqa: BLE001 — empty slate is valid
            return
        raw = self.memory.system.get_system_state(self._GAME_PREVIEWS_KEY)
        store = dict(raw) if isinstance(raw, dict) else {}
        changed = False
        for g in games:
            pk = g.get("game_id") or g.get("game_pk")
            if pk is None or str(pk) in store:
                continue
            try:
                if slate.game_state(g) == FINAL:
                    continue
                store[str(pk)] = build_game_preview(g, ctx)
                changed = True
            except Exception:  # noqa: BLE001 — one game ≠ skip the rest
                log.exception("mlb: game preview build failed for %s", pk)
        if changed:
            if len(store) > 40:                       # keep it bounded
                for stale in list(store.keys())[:-40]:
                    store.pop(stale, None)
            try:
                self.memory.system.set_system_state(self._GAME_PREVIEWS_KEY, store)
            except Exception:  # noqa: BLE001 — cache write is best-effort
                log.exception("mlb: cache game previews failed")

    def _refresh_game_theses(self, slate, ctx: dict, now: float) -> None:
        """Drive each coming-up game toward its angle verdict and publish on a
        two-stage timeline, caching each to system_state (keyed by pk) so the
        dashboard shows angles — or a clear "no angles" — for every in-window
        game. A fresh mid-day/morning start immediately backfills the window.

        Two publish stages, same good data — a timing decision, not a quality one:

          * PRELIMINARY (the wide early window): a lineup-INDEPENDENT angle — a
            pitcher-strikeout call, built entirely from the confirmed probable
            starter — publishes early, honestly labelled ``preliminary``, so the
            day's pitcher angles are live hours ahead. It is NOT recorded to the
            graded ledger yet (grading purity: only final angles are graded and
            sold as confident). Batter props stay lineup-gated — no early read is
            fabricated for a hitter who may not start.
          * FINAL (lineups confirmed, or first pitch imminent): the full card is
            recorded to the ledger and published. Each preliminary angle MATURES
            IN PLACE to final under the same ``angle_id`` — a buyer keeps the
            exact angle they unlocked, now the confirmed call.

        Buyer protection: a published pitcher angle whose starter is no longer
        the listed starter (scratched / swapped) is invalidated, so a buyer is
        told honestly rather than left holding a dead call. A game whose FINAL
        build is already published needs no more work; everything else is
        re-attempted each scan to mature / update. Final / out-of-window games
        are skipped. Best-effort — never raises."""
        from niches.mlb.game_schedule import in_delivery_window
        from niches.mlb.slate import FINAL, game_start_epoch
        from niches.mlb.staging import stage_cards
        from output_feed import publish_game_angles
        final_publish_min = cfg_get(
            self.config, "mlb_thesis_final_publish_minutes", 5)
        # The early window: how far ahead a lineup-independent (pitcher) angle may
        # publish preliminary. Widens the old 60-min alert lead so pitcher angles
        # are live hours ahead; batter props still only appear at the final call.
        prelim_lead = cfg_get(
            self.config, "mlb_thesis_preliminary_lead_minutes", 240)
        try:
            games = slate.games()
        except Exception:  # noqa: BLE001 — empty slate is valid
            return
        raw = self.memory.system.get_system_state(self._GAME_THESES_KEY)
        store = dict(raw) if isinstance(raw, dict) else {}
        changed = False
        for g in games:
            pk = g.get("game_id") or g.get("game_pk")
            if pk is None:
                continue
            key = str(int(pk))
            cached = store.get(key)
            # A game whose FINAL build we've already published is done; a not-yet-
            # final (preliminary / pending) game falls through to be matured.
            if isinstance(cached, dict) and cached.get("final"):
                continue
            try:
                if slate.game_state(g) == FINAL:
                    continue
                if not in_delivery_window(g.get("game_datetime"), now,
                                          prelim_lead):
                    continue
                epoch = game_start_epoch(g.get("game_datetime"))
                minutes_out = (epoch - now) / 60.0 if epoch is not None else 0.0
                build = self._build_thesis(g, ctx, minutes_out)
                # FINAL when the cast is confirmed, or first pitch is so close the
                # lineups aren't coming and the best-effort read is the answer.
                final = bool(build.lineups_confirmed
                             or minutes_out <= final_publish_min)
                # Stage the gate-passed cards for THIS publish: final → all cards;
                # else only the lineup-independent (pitcher-K) cards, preliminary.
                staged = stage_cards(build.all_cards, final=final)
                pub_cards = [c for c, _, _ in staged]
                if pub_cards:
                    # Only the FINAL card enters the graded ledger; a preliminary
                    # call is feed-only until it matures. _record_theses first so
                    # a maturing row can link its ledger id.
                    if final:
                        self._record_theses(pub_cards)
                    publish_game_angles(self.memory, g, build.all_cards,
                                        final=final)
                # Buyer protection: strike any published angle whose starter is
                # no longer starting this game.
                self._invalidate_dropped_angles(g, build)
                # …and the other half of the provisional-read bargain: once a
                # lineup is CONFIRMED, retract any live batter angle whose
                # subject isn't in it.
                self._retract_absent_batters(g)
                # Cache when there's something to show (published cards) or a
                # definitive verdict (a plain 'no angles'); a still-pending game
                # with nothing yet caches nothing, so the next scan keeps trying.
                if pub_cards or build.is_definitive:
                    store[key] = self._theses_cache_entry(
                        build, pub_cards, final, now)
                    changed = True
            except Exception:  # noqa: BLE001 — one game ≠ skip the rest
                log.exception("mlb: thesis refresh failed for %s", pk)
        if not changed:
            return
        if len(store) > 30:                               # keep it bounded
            for stale in list(store.keys())[:-30]:
                store.pop(stale, None)
        try:
            self.memory.system.set_system_state(self._GAME_THESES_KEY, store)
        except Exception:  # noqa: BLE001 — dashboard cache is best-effort
            log.exception("mlb: cache game theses failed")

    def _theses_cache_entry(self, build, pub_cards: list, final: bool,
                            now: float) -> dict:
        """The dashboard cache envelope for one game's build. Shows the published
        cards (preliminary or final) as ``ready``; an EMPTY verdict as a plain
        'no angles'; a still-pending game as neither (its early read carries the
        board). ``final`` is set ONLY for the confirmed call, so a preliminary
        game is re-attempted each scan to mature."""
        if pub_cards:
            status, cards, reason = "ready", list(pub_cards), build.reason
        elif build.is_definitive:            # a genuine EMPTY verdict
            status, cards, reason = build.status, [], build.reason
        else:                                # still resolving — no verdict yet
            status, cards, reason = None, [], build.reason
        return {"status": status, "cards": cards, "reason": reason,
                "as_of": now, "lineups_confirmed": bool(build.lineups_confirmed),
                "final": final, "feed_published": bool(pub_cards),
                "stage": ("final" if final else "preliminary") if pub_cards
                else None}

    def _retract_absent_batters(self, game: dict) -> None:
        """Void live batter angles the confirmed lineup contradicts.

        A batter prop can be published on an ASSUMED plate-appearance count in
        one narrow case: first pitch is imminent and no lineup ever posted.
        That is only defensible if the read is genuinely provisional — so when
        the lineup does arrive and says he isn't playing, the angle is pulled
        rather than left in front of someone who already unlocked it.

        Conservative by construction: the decision module fires only on a
        positive contradiction (confirmed lineup, both orders readable, player
        in neither). Best-effort — never raises."""
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return
        pk = game.get("matched_game_pk") or game.get("game_id") \
            or game.get("game_pk")
        try:
            from niches.mlb.lineup import fetch_lineup
            from niches.mlb.lineup_retraction import (RETRACTION_REASON,
                                                      contradicted_angle_ids)
            lineup = fetch_lineup(pk, {"mlb_stats_api":
                                       get_source("mlb_stats_api")})
            dead = contradicted_angle_ids(lineup, repo.angles_for_game(pk))
            if dead:
                from output_feed import invalidate_game_angles
                invalidate_game_angles(self.memory, dead, RETRACTION_REASON)
                log.info("mlb: retracted %d angle(s) for %s — absent from the "
                         "confirmed lineup", len(dead), pk)
        except Exception:  # noqa: BLE001 — retraction is best-effort
            log.exception("mlb: lineup retraction failed for %s", pk)

    def _invalidate_dropped_angles(self, game: dict, build) -> None:
        """Buyer protection for the earlier publish: invalidate any already-
        published, not-yet-matured pitcher angle whose starter is no longer one
        of this game's listed starters (a scratched / swapped probable). Fires
        ONLY on a positive signal — BOTH starters resolved and the angle's
        pitcher isn't one of them — so a mere dip below the confidence bar or a
        transient unresolved starter never invalidates a live call. Best-effort;
        a final angle (already graded) is never touched."""
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return
        starters = {s for s in build.starters if s}
        if len(starters) < 2:            # incomplete picture — don't guess scratch
            return
        pk = game.get("game_id") or game.get("game_pk")
        try:
            from niches.mlb.staging import preliminary_eligible
            from output_feed import invalidate_game_angles
            published = repo.angles_for_game(pk)
            dead = [r.get("angle_id") for r in published
                    if not r.get("invalidated")
                    and r.get("stage") != "final"
                    and preliminary_eligible(r.get("market_type"))
                    and r.get("player") not in starters]
            if dead:
                invalidate_game_angles(
                    self.memory, dead,
                    "starter scratched — no longer the game's listed starter")
        except Exception:  # noqa: BLE001 — invalidation is best-effort
            log.exception("mlb: dropped-angle invalidation failed for %s", pk)

    def settle_due_theses(self, now: float) -> int:
        """Per-scan housekeeping: settle delivered theses whose game has finaled,
        reading each subject's actual box-score line, then republish the per-type
        win-rates for the dashboard. Returns the count settled. Best-effort —
        never raises (the orchestrator treats a throw as 0)."""
        if self.memory is None:
            return 0
        try:
            from niches.mlb.thesis_settlement import settle_due_theses
            ctx = self._build_context()
            slate = ctx.get("mlb_slate")
            if slate is None:
                return 0
            n = settle_due_theses(self.memory, slate, ctx)
            self._publish_thesis_winrates()
            # Grade + publish receipts for any published angle whose ledger row
            # has settled (idempotent join — runs every pass, not just when this
            # scan settled something, so a lagging publish still catches up).
            self._publish_receipts()
            # Once a day: grade yesterday's settled calls against the CLOSING
            # market line (CLV) — credit-capped, paid-plan only.
            self._grade_clv_once_daily()
            # Once a day: grade every evidence factor on the settled record
            # (the attribution loop) and every data layer on its measured
            # contribution (the data audit). MLB has no epoch layer → None.
            from props_core.attribution_cycle import run_attribution_cycle
            from props_core.data_audit_cycle import run_data_audit_cycle
            run_attribution_cycle(self.memory, sport="mlb")
            run_data_audit_cycle(self.memory, sport="mlb")
            return n
        except Exception:  # noqa: BLE001 — settlement is best-effort
            log.exception("mlb: settle_due_theses failed")
            return 0

    def _publish_receipts(self) -> None:
        """Grade every settled-but-unreceipted published angle (the accuracy
        module owns the baseball wording; output_feed owns persistence) and
        append the receipts to the contract. Idempotent per angle_id;
        best-effort — a receipt failure never blocks settlement."""
        repo = getattr(self.memory, "output_feed", None) if self.memory else None
        if repo is None:
            return
        try:
            from niches.mlb.accuracy import build_receipt
            from output_feed import publish_results
            receipts = []
            for row in repo.pending_results(limit=300):
                rec = build_receipt(row)
                if rec is None:
                    continue
                receipts.append({**rec, "angle_id": row.get("angle_id"),
                                 "thesis_ledger_id": row.get("thesis_ledger_id"),
                                 "settled_at": row.get("settled_at")})
            if receipts:
                n = publish_results(self.memory, receipts)
                log.info("mlb: published %d angle receipt(s)", n)
        except Exception:  # noqa: BLE001 — receipts are best-effort
            log.exception("mlb: publish_receipts failed")

    def _grade_clv_once_daily(self) -> None:
        """Grade YESTERDAY's settled published angles against the closing
        consensus, at most once per day (state-guarded), under the daily
        historical-credit cap. Best-effort — a failed pass just retries on the
        next date rollover; the join is idempotent so nothing double-grades."""
        if not cfg_get(self.config, "the_odds_api_historical_enabled", True):
            return
        norm = (self.normalizers or {}).get("the_odds_api")
        if norm is None or not hasattr(norm, "get_player_props_at"):
            return
        try:
            from datetime import timedelta
            from core.timefmt import now_utc, to_central
            yesterday = (to_central(now_utc()).date()
                         - timedelta(days=1)).isoformat()
            state = self.memory.system.get_system_state(self._CLV_STATE_KEY)
            if isinstance(state, dict) and state.get("date_ct") == yesterday:
                return                       # already graded for this date
            from niches.mlb.clv import grade_closing_lines
            source = get_source("the_odds_api")
            cost_fn = getattr(source, "historical_event_odds_cost", None) \
                if source is not None else None
            n = grade_closing_lines(
                self.memory, norm, yesterday,
                daily_credit_cap=cfg_get(
                    self.config, "the_odds_api_historical_daily_credit_cap",
                    250),
                cost_fn=cost_fn)
            self.memory.system.set_system_state(
                self._CLV_STATE_KEY, {"date_ct": yesterday, "graded": n,
                                      "at": time.time()})
        except Exception:  # noqa: BLE001 — CLV grading is best-effort
            log.exception("mlb: closing-line grading failed")

    def _publish_thesis_winrates(self) -> None:
        """Snapshot the settled per-type ROI + calibration to system_state for the
        dashboard 'which angles actually profit' panel — the money/honesty
        scoreboard. (Raw win-rate stays published too for continuity.)"""
        repo = getattr(self.memory, "mlb_thesis", None)
        if repo is None:
            return
        try:
            self.memory.system.set_system_state(
                self._THESIS_WINRATES_KEY, repo.type_winrates())
            self.memory.system.set_system_state(
                self._THESIS_ROI_KEY, repo.type_roi())
            self.memory.system.set_system_state(
                self._THESIS_CALIBRATION_KEY, repo.type_calibration())
        except Exception:  # noqa: BLE001 — best-effort
            log.exception("mlb: publish_thesis_winrates failed")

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
            # Today's slate + game-time/live state, and the player->game lookup
            # the prop pipeline keys its day-of focus and matchup resolution off.
            "mlb_slate": MLBSlate(
                get_source("mlb_stats_api"),
                pregame_hours=cfg_get(self.config, "mlb_pregame_window_hours",
                                      3.0)),
            # How far ahead of first pitch angles may publish — the SAME lead the
            # delivery gate uses, carried onto the board so the site can show
            # "angles post at 8:10" instead of an open-ended "in the oven".
            "mlb_angles_lead_minutes": cfg_get(
                self.config, "mlb_thesis_preliminary_lead_minutes", 240),
            # Player-prop consensus (event-odds), capped and budget-gated; None
            # when The Odds API isn't wired or event odds are off.
            "mlb_prop_consensus": self._prop_consensus(),
            "mlb_consensus_blend_weight": cfg_get(
                self.config, "mlb_consensus_blend_weight", 0.40),
            # Per-prop-type rolling-blend weights tuned from live settlements
            # (calibration.py). Computed once per scan; models read their type's
            # weight via calibration.blend_weight_for. Empty => global default.
            "mlb_blend_weights": mlb_blend_weight_overrides(
                self.memory, self.config),
            # Learned per-prop-type probability corrections from settled angle
            # outcomes (holdout-gated, bounded). Computed once per scan; the angle
            # generator nudges each model_prob toward what actually happens. Empty
            # until enough angles have settled — so early angles are unchanged.
            "mlb_thesis_prob_shifts": self._thesis_prob_shifts(),
            # Learned per-type baselines (the "typical" rate an edge is measured
            # against) from settled event rates, shrunk toward the v1 default.
            # Grounds back/fade direction in reality. Empty until enough settle.
            "mlb_thesis_baselines": self._thesis_baselines(),
            # Per-bet-type structural-predictability scores (bet_priority),
            # empirically tilted once a type has a settled track record.
            # Computed once per scan; stamped onto every published angle.
            "mlb_bet_priority": self._bet_priority_scores(),
            # Per-(type, side) settled record (ROI + CLV) — the trust table the
            # market-shrink calibration reads when pricing each angle's edge.
            # Computed once per scan; empty until angles settle (full shrink to
            # the unproven prior, i.e. market-heavy).
            "mlb_side_track": self._side_track(),
            # Today's injury report (normalized name -> status), built once per
            # scan from ESPN. A player ruled OUT gets no angle; day-to-day warns.
            "mlb_injury_index": self._injury_index(),
            # Team-keyed OUT lists (the opponent-side read for pitcher props).
            "mlb_team_injury_index": self._team_injury_index(),
            # Sprint 15: models append CanonicalMeta dicts here as they consult
            # normalizers; predict() attaches the list to the Prediction.
            "data_sources_consulted": [],
            # The data-confidence dial: the audit's layer verdicts, riding
            # into the build ONLY when the flag is on (default OFF) — pricing
            # without a proven load-bearing layer then costs confidence.
            "data_audit_layers": self._data_audit_layers(),
            "niche_name": "mlb",
            "config": self.config,
        }

    def _data_audit_layers(self) -> list:
        """The stored data-audit layer report for the dial — empty (dial
        inert) unless ``mlb_data_confidence_enabled`` is ON."""
        if not bool(cfg_get(self.config, "mlb_data_confidence_enabled",
                            False)):
            return []
        try:
            rep = self.memory.system.get_system_state("mlb_data_audit") or {}
            return list(rep.get("layers") or [])
        except Exception:  # noqa: BLE001 — the dial degrades to inert
            return []

    def _prop_consensus(self) -> Optional["MLBPropConsensus"]:
        """The player-prop consensus lookup for this scan, or None when The Odds
        API normalizer isn't wired or event odds are disabled. Hard-capped to a
        few games per day so the free credit budget survives the season."""
        if not cfg_get(self.config, "the_odds_api_event_odds_enabled", False):
            return None
        norm = (self.normalizers or {}).get("the_odds_api")
        if norm is None:
            return None
        return MLBPropConsensus(
            norm,
            max_games=cfg_get(
                self.config, "the_odds_api_event_odds_max_games_per_day", 3),
            markets=cfg_get(self.config, "the_odds_api_player_prop_markets",
                            None),
            window_hours=cfg_get(
                self.config, "the_odds_api_event_odds_window_hours", None))

    # --------------------------------------------------- one-time data builds
    def bootstrap_unfollow_kalshi_in_thesis_mode(self) -> dict:
        """Thesis-only housekeeping: when the Kalshi pipeline is off, the niche no
        longer trades markets, so leftover followed Kalshi props from a prior
        trading run are dead weight on the portfolio and the auditor. Unfollow them
        once. A no-op when the pipeline is on or nothing is followed; idempotent —
        it simply finds nothing to clear on later startups."""
        cap = {"capability": "mlb_thesis_only_unfollow_v1"}
        if self.memory is None or cfg_get(self.config,
                                          "kalshi_pipeline_enabled", False):
            return {"status": "already_complete", **cap}
        try:
            followed = self.memory.get_followed_markets("mlb") or []
        except Exception:  # noqa: BLE001 — housekeeping is best-effort
            followed = []
        cleared = 0
        for m in followed:
            mid = m.get("market_id")
            if not mid:
                continue
            try:
                self.memory.mark_unfollowed(mid, "thesis-only mode: niche no "
                                            "longer trades Kalshi markets")
                cleared += 1
            except Exception:  # noqa: BLE001 — one bad row ≠ stop the sweep
                log.exception("mlb: unfollow failed for %s", mid)
        if cleared:
            log.info("mlb: thesis-only housekeeping unfollowed %d leftover "
                     "Kalshi market(s)", cleared)
        return {"status": "complete" if cleared else "already_complete", **cap}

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
        per-prop settlements. Returns an explicit empty result so the feedback
        loop treats it as 'no offline data' rather than erroring."""
        return {"model": "mlb_pitcher_strikeouts_v1", "n": 0,
                "error": "no offline backtest; calibration accrues from live "
                         "settlements"}

    def data_freshness(self) -> float:
        return self._last_data_at or time.time()
