"""Market memory — the intelligence layer (facade).

Single responsibility of THIS module: be the stable, single entry point to the
market-memory database. It owns no SQL and no business logic of its own. It
composes the shared :class:`store.db.Database` core with the bounded-context
repositories under ``store/repos/`` (and the learning extractor under
``learning/``), and exposes each as a public attribute:

    memory.markets        markets, predictions, priority/follow, settlement
    memory.series         Kalshi series classifications
    memory.data_requests  human + AI data-acquisition requests
    memory.web_search     web-search cache, rate-limit log, per-market calls
    memory.learnings      structured learnings (store/retrieve)
    memory.calibration    per-model rolling Brier + per-subject history
    memory.players        player display-name ⇄ handle crosswalk
    memory.mlb_players    MLB player identity ⇄ id, stats cache, injury state
    memory.api_credits    metered API monthly credit usage (quota guard)
    memory.titled_tuesday Titled Tuesday history + win-rate calibrations
    memory.ai_cache       AI research cache
    memory.capabilities   capability registry + pending + most-recent
    memory.decisions      immutable decision snapshots + resolution
    memory.suggestions    improvement-suggestion queue
    memory.audit          audit-cycle history + audited-markets hygiene
    memory.startup        startup audits, capability snapshots, rotations
    memory.system         dashboard commands, niche toggles, state, phase, errors
    memory.maintenance    scoped cross-context resets (per-niche memory wipe)
    memory.subject_ratings  online per-subject residual learning

WHY THIS IS A FACADE, NOT A GOD OBJECT
--------------------------------------
The former ``MarketMemory`` carried ~95 methods and every table's SQL in one
class. That logic now lives in the repositories — each a small, independently
testable single-responsibility unit sharing one connection/lock/WAL file (so
transactional integrity is fully preserved). The methods below remain ONLY so
the dozens of existing call sites keep working unchanged; every one is a literal
one-line delegation to a repository. There is intentionally no logic here, so
this class cannot re-accrete responsibilities: a new persistence concern is a
new repository, never another method that *does* something on this class.
``tests/test_market_memory_facade.py`` enforces that invariant.
"""

from __future__ import annotations

from learning.extraction import LearningExtractor
from store.db import Database
from store.migrations import MEMORY as MEMORY_MIGRATIONS
from store.repos import (
    AIResearchCacheRepo, ApiCreditRepo, AuditRepo, CalibrationRepo,
    CapabilitiesRepo, DataRequestsRepo, DecisionsRepo, LearningsRepo,
    MarketsRepo, MemoryMaintenanceRepo, MLBMatchupRepo, MLBPlayerRepo,
    MLBThesisRepo, MLBTickerPatternRepo, OutputFeedRepo, PlayerHandleRepo,
    SeriesRepo, StartupRepo, SuggestionsRepo, SystemRepo, TitledTuesdayRepo,
    WebSearchRepo,
)
from store.subject_ratings import SubjectRatingStore


class MarketMemory:
    """Logic-free facade over the Database core + bounded-context repositories.

    Construct one per process; it owns the single connection. Prefer addressing
    the repositories directly (``memory.markets.upsert_market(...)``) in new
    code; the flat ``memory.upsert_market(...)`` methods are compatibility
    delegations for existing call sites."""

    def __init__(self, path: str = "onus4_memory.sqlite") -> None:
        self.path = path
        self._db = Database(path, MEMORY_MIGRATIONS)

        # Bounded-context repositories — each owns one table-family's SQL.
        self.markets = MarketsRepo(self._db)
        self.series = SeriesRepo(self._db)
        self.data_requests = DataRequestsRepo(self._db)
        self.web_search = WebSearchRepo(self._db)
        self.learnings = LearningsRepo(self._db)
        self.calibration = CalibrationRepo(self._db)
        self.players = PlayerHandleRepo(self._db)
        self.mlb_players = MLBPlayerRepo(self._db)
        self.mlb_ticker_patterns = MLBTickerPatternRepo(self._db)
        self.mlb_matchup = MLBMatchupRepo(self._db)
        self.mlb_thesis = MLBThesisRepo(self._db)
        # The WNBA's graded ledger — the SAME sport-parameterized repo over its
        # own isolated tables, so its cold-start learning never touches MLB's
        # settled history. Every consumer resolves it by the naming convention
        # (memory.{sport}_thesis).
        self.wnba_thesis = MLBThesisRepo(
            self._db, table="wnba_thesis_ledger",
            rejections_table="wnba_angle_rejections")
        # Basketball player identity (ESPN athlete ids) — per-league table.
        from store.repos.basketball_players import BasketballPlayerRepo
        self.wnba_players = BasketballPlayerRepo(self._db,
                                                 table="wnba_players")
        # The Premier League's graded ledger + identity — same repos, its own
        # isolated tables (the third sport, resolved by the same convention).
        self.epl_thesis = MLBThesisRepo(
            self._db, table="epl_thesis_ledger",
            rejections_table="epl_angle_rejections")
        self.epl_players = BasketballPlayerRepo(self._db, table="epl_players")
        self.output_feed = OutputFeedRepo(self._db)
        self.api_credits = ApiCreditRepo(self._db)
        self.titled_tuesday = TitledTuesdayRepo(self._db)
        self.ai_cache = AIResearchCacheRepo(self._db)
        self.capabilities = CapabilitiesRepo(self._db)
        self.decisions = DecisionsRepo(self._db)
        self.suggestions = SuggestionsRepo(self._db)
        self.audit = AuditRepo(self._db)
        self.startup = StartupRepo(self._db)
        self.system = SystemRepo(self._db)
        self.maintenance = MemoryMaintenanceRepo(self._db)

        # Online per-subject learning shares the same connection via the legacy
        # _query/_execute surface this facade still exposes.
        self.subject_ratings = SubjectRatingStore(self)

        # The batch learning algorithm (reads via the core, writes via the repo).
        self._learning = LearningExtractor(self._db, self.learnings)

    def close(self) -> None:
        self._db.close()

    # ----------------------------------------------------- connection surface
    # Preserved for the handful of callers that share this connection directly
    # (SubjectRatingStore, the settlement poller's bespoke query, a few tests).
    @property
    def _conn(self):
        return self._db._conn

    @property
    def _lock(self):
        return self._db._lock

    def _execute(self, sql: str, params: tuple = ()) -> None:
        self._db.execute(sql, params)

    def _query(self, sql: str, params: tuple = ()):
        return self._db.query(sql, params)

    # ======================================================= markets / book
    def upsert_market(self, market):
        return self.markets.upsert_market(market)

    def get_known_markets(self, niche, settled=False):
        return self.markets.get_known_markets(niche, settled)

    def is_known(self, market_id):
        return self.markets.is_known(market_id)

    def get_market(self, market_id):
        return self.markets.get_market(market_id)

    def get_market_history_for_subject(self, niche, subject):
        return self.markets.get_market_history_for_subject(niche, subject)

    def merge_market_metadata(self, market_id, patch):
        return self.markets.merge_market_metadata(market_id, patch)

    def record_priority(self, market_id, niche, score, rank, reason, predicted):
        return self.markets.record_priority(market_id, niche, score, rank,
                                             reason, predicted)

    def get_tracked_markets(self, niche):
        return self.markets.get_tracked_markets(niche)

    def mark_following(self, market_id, niche, reason):
        return self.markets.mark_following(market_id, niche, reason)

    def get_followed_markets(self, niche):
        return self.markets.get_followed_markets(niche)

    def mark_unfollowed(self, market_id, reason):
        return self.markets.mark_unfollowed(market_id, reason)

    def record_prediction(self, market_id, niche, prediction_data):
        return self.markets.record_prediction(market_id, niche, prediction_data)

    def get_latest_prediction(self, market_id):
        return self.markets.get_latest_prediction(market_id)

    def settle_market(self, market_id, outcome_yes):
        return self.markets.settle_market(market_id, outcome_yes)

    def get_unsettled_markets(self, niche):
        return self.markets.get_unsettled_markets(niche)

    def get_recent_predictions(self, niche, lookback_hours=1.0, limit=200):
        return self.markets.get_recent_predictions(niche, lookback_hours, limit)

    def count_predictions_for_subject(self, niche, subject):
        return self.markets.count_predictions_for_subject(niche, subject)

    # ======================================================= series
    def get_series_classification(self, series_ticker, niche):
        return self.series.get_series_classification(series_ticker, niche)

    def set_series_classification(self, series_ticker, niche, classification,
                                  confidence=None, method="", reasoning="",
                                  title="", category=""):
        return self.series.set_series_classification(
            series_ticker, niche, classification, confidence, method, reasoning,
            title, category)

    def get_classified_series(self, niche, classification="match"):
        return self.series.get_classified_series(niche, classification)

    # ======================================================= data requests
    def record_pending_data_request(self, market_id, data_source, description,
                                    niche=""):
        return self.data_requests.record_pending_data_request(
            market_id, data_source, description, niche)

    def get_pending_data_requests(self):
        return self.data_requests.get_pending_data_requests()

    def mark_data_request_fulfilled(self, data_source):
        return self.data_requests.mark_data_request_fulfilled(data_source)

    def record_ai_data_request(self, niche, market_id, source, request_type,
                               params, was_useful, delta_prob):
        return self.data_requests.record_ai_data_request(
            niche, market_id, source, request_type, params, was_useful,
            delta_prob)

    def get_useful_data_patterns(self, niche):
        return self.data_requests.get_useful_data_patterns(niche)

    # ======================================================= web search
    def get_cached_search(self, niche, subject, query):
        return self.web_search.get_cached_search(niche, subject, query)

    def cache_search(self, niche, subject, query, results, ttl_hours=24.0):
        return self.web_search.cache_search(niche, subject, query, results,
                                            ttl_hours)

    def record_web_search_usage(self, purpose, scope_key):
        return self.web_search.record_web_search_usage(purpose, scope_key)

    def count_web_search_usage(self, purpose, scope_key, since_epoch):
        return self.web_search.count_web_search_usage(purpose, scope_key,
                                                      since_epoch)

    def record_web_search_call(self, market_id, niche, query, purpose,
                               cache_hit, snippet=""):
        return self.web_search.record_web_search_call(
            market_id, niche, query, purpose, cache_hit, snippet)

    def get_web_search_calls_for_market(self, market_id, since_epoch=0.0):
        return self.web_search.get_web_search_calls_for_market(market_id,
                                                               since_epoch)

    def get_web_search_activity(self, hours=24.0):
        return self.web_search.get_web_search_activity(hours)

    # ======================================================= learnings
    def add_learning(self, niche, learning_type, subject, key, value,
                     confidence, sample_size):
        return self.learnings.add_learning(niche, learning_type, subject, key,
                                           value, confidence, sample_size)

    def get_learnings(self, niche, subject=None):
        return self.learnings.get_learnings(niche, subject)

    def extract_and_store_learnings(self, niche, min_sample=5,
                                    min_confidence=0.65):
        return self._learning.extract_and_store(niche, min_sample,
                                                min_confidence)

    # ======================================================= calibration
    def get_recent_calibration(self, niche, n=20):
        return self.calibration.get_recent_calibration(niche, n)

    def record_outcome_for_calibration(self, market_id, niche, model_name,
                                       market_type, predicted_prob,
                                       ai_adjusted_prob, outcome_yes,
                                       subjects=None):
        return self.calibration.record_outcome_for_calibration(
            market_id, niche, model_name, market_type, predicted_prob,
            ai_adjusted_prob, outcome_yes, subjects)

    def get_model_calibration(self, niche, model_name, market_type, window=100):
        return self.calibration.get_model_calibration(niche, model_name,
                                                      market_type, window)

    def get_subject_history(self, niche, subject, market_type=None, limit=20):
        return self.calibration.get_subject_history(niche, subject, market_type,
                                                    limit)

    # ======================================================= players
    def get_player_handle(self, display_name):
        return self.players.get_player_handle(display_name)

    def set_player_handle(self, display_name, handle, platform=None,
                          blitz_rating=None, rapid_rating=None,
                          classical_rating=None, fail_count=0):
        return self.players.set_player_handle(
            display_name, handle, platform, blitz_rating, rapid_rating,
            classical_rating, fail_count)

    def find_titled_handle_by_fuzzy_name(self, normalized):
        return self.players.find_titled_handle_by_fuzzy_name(normalized)

    def upsert_player_handle_alias(self, display_name, handle, platform=None,
                                   blitz_rating=None, rapid_rating=None,
                                   classical_rating=None, canonical_handle=None,
                                   is_titled=None):
        return self.players.upsert_player_handle_alias(
            display_name, handle, platform, blitz_rating, rapid_rating,
            classical_rating, canonical_handle, is_titled)

    def upsert_player_handle_negative_cache(self, display_name, fail_count=1):
        return self.players.upsert_player_handle_negative_cache(display_name,
                                                                fail_count)

    def search_player_handles(self, fragment, limit=5):
        return self.players.search_player_handles(fragment, limit)

    def player_handle_count(self):
        return self.players.player_handle_count()

    def list_attempted_player_handles(self):
        return self.players.list_attempted_player_handles()

    def upsert_player_handle(self, handle, stats):
        return self.players.upsert_player_handle(handle, stats)

    def upsert_player_handle_failure(self, handle, reason):
        return self.players.upsert_player_handle_failure(handle, reason)

    def get_rating_for_handle(self, handle):
        return self.players.get_rating_for_handle(handle)

    # ======================================================= titled tuesday
    def record_tt_event(self, event_date, event_type, field_size, rounds,
                        winner_handle, top_3, raw_json=""):
        return self.titled_tuesday.record_tt_event(
            event_date, event_type, field_size, rounds, winner_handle, top_3,
            raw_json)

    def record_tt_results(self, event_date, results):
        return self.titled_tuesday.record_tt_results(event_date, results)

    def tt_event_count(self):
        return self.titled_tuesday.tt_event_count()

    def has_tt_event(self, event_date):
        return self.titled_tuesday.has_tt_event(event_date)

    def get_tt_handle_winrate(self, handle):
        return self.titled_tuesday.get_tt_handle_winrate(handle)

    def get_tt_rating_band_winrate(self, rating, band=50):
        return self.titled_tuesday.get_tt_rating_band_winrate(rating, band)

    # ======================================================= AI research cache
    def get_cached_ai_research(self, cache_key, max_age_hours=6.0):
        return self.ai_cache.get_cached_ai_research(cache_key, max_age_hours)

    def set_cached_ai_research(self, cache_key, result, ttl_hours=6.0):
        return self.ai_cache.set_cached_ai_research(cache_key, result, ttl_hours)

    # ======================================================= capabilities
    def mark_capability_added(self, name, niche):
        return self.capabilities.mark_capability_added(name, niche)

    def has_capability(self, name, niche):
        return self.capabilities.has_capability(name, niche)

    def mark_capability_pending(self, name, niche, market_id):
        return self.capabilities.mark_capability_pending(name, niche, market_id)

    def get_pending_capability_markets(self, name, niche):
        return self.capabilities.get_pending_capability_markets(name, niche)

    def resolve_capability_pending(self, name, niche):
        return self.capabilities.resolve_capability_pending(name, niche)

    def list_capabilities_added(self):
        return self.capabilities.list_capabilities_added()

    def get_most_recent_capability(self, niche):
        return self.capabilities.get_most_recent_capability(niche)

    # ======================================================= decisions
    def record_decision(self, market_id, niche, direction, probability,
                        confidence, confidence_components=None, quant_prob=None,
                        quant_model=None, ai_adjusted_prob=None,
                        ai_confidence=None, ai_reasoning=None,
                        evidence_used=None, web_search_calls=None,
                        data_wishlist=None, market_state=None,
                        origin="scheduled", data_sources_consulted=None,
                        summary=None, key_points=None, quant_flags=None):
        return self.decisions.record_decision(
            market_id, niche, direction, probability, confidence,
            confidence_components, quant_prob, quant_model, ai_adjusted_prob,
            ai_confidence, ai_reasoning, evidence_used, web_search_calls,
            data_wishlist, market_state, origin, data_sources_consulted,
            summary, key_points, quant_flags)

    def get_decisions_for_market(self, market_id):
        return self.decisions.get_decisions_for_market(market_id)

    def get_latest_decision(self, market_id):
        return self.decisions.get_latest_decision(market_id)

    def resolve_decisions(self, market_id, outcome_yes):
        return self.decisions.resolve_decisions(market_id, outcome_yes)

    def get_resolved_decisions(self, niche=None, limit=500):
        return self.decisions.get_resolved_decisions(niche, limit)

    def get_recent_decisions(self, niche=None, since_iso=None, limit=2000):
        return self.decisions.get_recent_decisions(niche, since_iso, limit)

    # ======================================================= suggestions
    def upsert_suggestion(self, s):
        return self.suggestions.upsert_suggestion(s)

    def get_suggestion(self, suggestion_id):
        return self.suggestions.get_suggestion(suggestion_id)

    def get_open_suggestions(self, niche=None, min_severity=1):
        return self.suggestions.get_open_suggestions(niche, min_severity)

    def mark_suggestion_status(self, suggestion_id, status, note="",
                               fixed_in_commit="", obsoleted_by="operator"):
        return self.suggestions.mark_suggestion_status(
            suggestion_id, status, note, fixed_in_commit, obsoleted_by)

    def recent_high_severity_suggestion_market_ids(self, hours=1.0,
                                                   min_severity=4):
        return self.suggestions.recent_high_severity_suggestion_market_ids(
            hours, min_severity)

    # ======================================================= audit
    def get_audit_history(self, limit=50):
        return self.audit.get_audit_history(limit)

    def record_audit_start(self):
        return self.audit.record_audit_start()

    def record_audit_complete(self, audit_id, sample_size=0, new_suggestions=0,
                              resurfaced=0, obsoleted=0, error=""):
        return self.audit.record_audit_complete(
            audit_id, sample_size, new_suggestions, resurfaced, obsoleted, error)

    def record_audited_markets(self, market_ids):
        return self.audit.record_audited_markets(market_ids)

    def recently_audited_market_ids(self, hours=24.0):
        return self.audit.recently_audited_market_ids(hours)

    # ======================================================= startup / portfolio
    def save_startup_audit(self, record):
        return self.startup.save_startup_audit(record)

    def get_startup_audits(self, limit=50):
        return self.startup.get_startup_audits(limit)

    def get_startup_audit(self, startup_id):
        return self.startup.get_startup_audit(startup_id)

    def get_latest_startup_audit(self):
        return self.startup.get_latest_startup_audit()

    def save_capability_snapshot(self, snapshot, associated_startup_id=None,
                                 associated_shutdown_id=None):
        return self.startup.save_capability_snapshot(
            snapshot, associated_startup_id, associated_shutdown_id)

    def get_last_shutdown_capability_snapshot(self):
        return self.startup.get_last_shutdown_capability_snapshot()

    def record_portfolio_rotation(self, niche, dropped_market_id,
                                  dropped_market_score, added_market_id,
                                  added_market_score, rationale="",
                                  origin="mid_session"):
        return self.startup.record_portfolio_rotation(
            niche, dropped_market_id, dropped_market_score, added_market_id,
            added_market_score, rationale, origin)

    def get_portfolio_rotations(self, niche=None, limit=100):
        return self.startup.get_portfolio_rotations(niche, limit)

    # ======================================================= system / control
    def get_pending_dashboard_commands(self, limit=50):
        return self.system.get_pending_dashboard_commands(limit)

    def mark_dashboard_command(self, command_id, status, result_message=""):
        return self.system.mark_dashboard_command(command_id, status,
                                                  result_message)

    def get_niche_status(self, niche):
        return self.system.get_niche_status(niche)

    def list_niche_statuses(self):
        return self.system.list_niche_statuses()

    def set_niche_enabled(self, niche, enabled, reason="", notes=""):
        return self.system.set_niche_enabled(niche, enabled, reason, notes)

    def set_system_state(self, key, value):
        return self.system.set_system_state(key, value)

    def get_system_state(self, key):
        return self.system.get_system_state(key)

    def update_orchestrator_phase(self, phase, detail=None):
        return self.system.update_orchestrator_phase(phase, detail)

    def get_orchestrator_state(self):
        return self.system.get_orchestrator_state()

    def record_recent_error(self, severity, module, message, context=None,
                            max_rows=1000):
        return self.system.record_recent_error(severity, module, message,
                                               context, max_rows)

    def get_recent_errors(self, limit=200):
        return self.system.get_recent_errors(limit)
