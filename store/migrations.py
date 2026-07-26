"""Versioned, idempotent schema migrations for onus4 databases.

The durability fix: the Sprint 5 → 6 transition required deleting the SQLite
files because the schema changed. That can't keep happening. Each migration is
a function taking a ``sqlite3.Connection``; migrations run in order on startup,
are recorded in a per-database ``schema_versions`` table, and never re-run.

onus4 has two databases — the market-memory store and the append-only ledger —
each with its own schema and its own migration list (``MEMORY`` / ``LEDGER``).
This module owns only the framework and the surgical migration steps; it holds
no business logic about what the schema *means* (that lives in the stores).

Adding a new migration:
  1. Append a function under the right registry with ``@MEMORY.register(N, ...)``
     or ``@LEDGER.register(N, ...)`` — N is the next integer for that database.
  2. Make it idempotent (CREATE ... IF NOT EXISTS, PRAGMA-guarded ALTERs).
Never delete a database again.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Callable

log = logging.getLogger(__name__)


class Migrations:
    """A registry of ordered, idempotent migrations for one database."""

    def __init__(self, label: str) -> None:
        self.label = label
        # (version, name, fn), kept sorted by version at run time.
        self._migrations: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = []

    def register(self, version: int, name: str):
        """Decorator: register a migration at ``version`` with ``name``."""
        def deco(fn):
            self._migrations.append((version, name, fn))
            return fn
        return deco

    def ensure_schema(self, conn: sqlite3.Connection) -> int:
        """Run all pending migrations in order. Returns the count applied."""
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_versions (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        applied = {row[0] for row in
                   conn.execute("SELECT version FROM schema_versions").fetchall()}
        done: list[str] = []
        for version, name, fn in sorted(self._migrations, key=lambda m: m[0]):
            if version in applied:
                continue
            fn(conn)
            conn.execute(
                "INSERT INTO schema_versions (version, name) VALUES (?, ?)",
                (version, name))
            conn.commit()
            done.append(name)
        if done:
            log.info("%s: applied %d migration(s): %s",
                     self.label, len(done), ", ".join(done))
        return len(done)


# Niche-bearing tables get the esports → cs2 rename. Listed per database.
_MEMORY_NICHE_TABLES = ("discovered_markets", "market_predictions",
                        "market_learnings", "ai_data_requests",
                        "series_classifications", "pending_data_requests",
                        "web_search_cache")
_LEDGER_NICHE_TABLES = ("predictions", "bet_intents")


# ======================================================================
# Market-memory database
# ======================================================================
MEMORY = Migrations("market_memory")


@MEMORY.register(1, "initial_schema")
def _mem_001_initial(conn: sqlite3.Connection) -> None:
    """Sprint 1-4 market-memory tables (Sprint 5 columns land in migration 2)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS discovered_markets (
            market_id TEXT PRIMARY KEY,
            niche TEXT NOT NULL,
            series_ticker TEXT,
            event_ticker TEXT,
            title TEXT,
            category TEXT,
            metadata_json TEXT,
            first_seen_at TEXT,
            last_seen_at TEXT,
            closes_at TEXT,
            settled INTEGER DEFAULT 0,
            outcome_yes INTEGER,
            volume_at_discovery INTEGER,
            volume_at_close INTEGER
        );
        CREATE TABLE IF NOT EXISTS market_predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_id TEXT NOT NULL,
            niche TEXT NOT NULL,
            predicted_at TEXT,
            model_prob REAL,
            ai_adjusted_prob REAL,
            implied_prob REAL,
            net_edge REAL,
            decision TEXT,
            pass_reason TEXT,
            outcome_correct INTEGER,
            FOREIGN KEY(market_id) REFERENCES discovered_markets(market_id)
        );
        CREATE TABLE IF NOT EXISTS market_learnings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            niche TEXT NOT NULL,
            learning_type TEXT,
            subject TEXT,
            key TEXT,
            value_json TEXT,
            confidence REAL,
            sample_size INTEGER,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS series_classifications (
            series_ticker TEXT NOT NULL,
            niche TEXT NOT NULL,
            classification TEXT NOT NULL,
            confidence REAL,
            method TEXT,
            reasoning TEXT,
            title TEXT,
            category TEXT,
            classified_at TEXT,
            PRIMARY KEY(series_ticker, niche)
        );
        CREATE TABLE IF NOT EXISTS ai_data_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            niche TEXT,
            market_id TEXT,
            source_name TEXT,
            request_type TEXT,
            request_params_json TEXT,
            was_useful INTEGER,
            delta_prob REAL,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS pending_data_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_id TEXT,
            niche TEXT,
            data_source TEXT,
            description TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT,
            fulfilled_at TEXT
        );
        CREATE TABLE IF NOT EXISTS web_search_cache (
            cache_key TEXT PRIMARY KEY,
            niche TEXT,
            subject TEXT,
            query TEXT,
            results_json TEXT,
            created_at TEXT,
            expires_at_epoch REAL
        );
        CREATE INDEX IF NOT EXISTS idx_sc_niche ON series_classifications(niche, classification);
        CREATE INDEX IF NOT EXISTS idx_dm_niche ON discovered_markets(niche, settled);
        CREATE INDEX IF NOT EXISTS idx_mp_market ON market_predictions(market_id);
        CREATE INDEX IF NOT EXISTS idx_mp_niche ON market_predictions(niche);
        CREATE INDEX IF NOT EXISTS idx_pdr_status ON pending_data_requests(status);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_learning_unique
            ON market_learnings(niche, learning_type, subject, key);
    """)


@MEMORY.register(2, "add_following_columns")
def _mem_002_following(conn: sqlite3.Connection) -> None:
    """Sprint 5 prioritization + pause/resume columns on discovered_markets,
    plus the following index. Idempotent: only ALTERs columns that are missing."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(discovered_markets)")}
    for col, ddl in (("priority_score", "REAL"),
                     ("priority_rank", "INTEGER"),
                     ("priority_reason", "TEXT"),
                     ("priority_at", "TEXT"),
                     ("following", "INTEGER DEFAULT 0"),
                     ("follow_reason", "TEXT"),
                     ("follow_at", "TEXT")):
        if col not in cols:
            conn.execute(
                f"ALTER TABLE discovered_markets ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dm_following "
                 "ON discovered_markets(niche, following)")


@MEMORY.register(3, "rename_esports_to_cs2")
def _mem_003_rename_cs2(conn: sqlite3.Connection) -> None:
    """Rename niche='esports' to niche='cs2' in every niche-bearing table."""
    for table in _MEMORY_NICHE_TABLES:
        conn.execute(f"UPDATE {table} SET niche='cs2' WHERE niche='esports'")


@MEMORY.register(4, "model_predictions_settled")
def _mem_004_model_calibration(conn: sqlite3.Connection) -> None:
    """Sprint 7 §4: the active-learning data points. One row per settled market
    per model, carrying the predicted prob, the AI-adjusted prob, the realized
    outcome, and the market's subjects — the raw material for rolling-Brier
    calibration and per-subject history at prediction time."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS model_predictions_settled (
            market_id TEXT NOT NULL,
            niche TEXT NOT NULL,
            model_name TEXT NOT NULL,
            market_type TEXT NOT NULL,
            subjects_json TEXT,
            predicted_prob REAL,
            ai_adjusted_prob REAL,
            outcome_yes INTEGER,
            settled_at TEXT,
            PRIMARY KEY (market_id, model_name)
        );
        CREATE INDEX IF NOT EXISTS idx_mps_lookup
            ON model_predictions_settled (niche, model_name, market_type, settled_at DESC);
        CREATE INDEX IF NOT EXISTS idx_mps_subject
            ON model_predictions_settled (niche, subjects_json, settled_at DESC);
    """)


@MEMORY.register(5, "player_handles")
def _mem_005_player_handles(conn: sqlite3.Connection) -> None:
    """Sprint 7 §5a: the name→handle crosswalk. NULL handle = negative cache
    (player not resolvable yet; don't retry for a while)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS player_handles (
            display_name TEXT PRIMARY KEY,
            handle TEXT,
            platform TEXT,
            blitz_rating INTEGER,
            rapid_rating INTEGER,
            classical_rating INTEGER,
            last_verified_at TEXT NOT NULL,
            fail_count INTEGER DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_player_handles_handle
            ON player_handles (handle);
    """)


@MEMORY.register(6, "titled_tuesday_history")
def _mem_006_titled_tuesday(conn: sqlite3.Connection) -> None:
    """Sprint 7 §5b: historical Titled Tuesday events + per-player results,
    backfilled from Chess.com's free tournament API. Powers empirical
    rating-tier win rates so the tournament-winner model stops flooring at
    0.001."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS titled_tuesday_events (
            event_date TEXT PRIMARY KEY,
            event_type TEXT,
            field_size INTEGER,
            rounds INTEGER,
            winner_handle TEXT,
            top_3_handles TEXT,
            raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS titled_tuesday_results (
            event_date TEXT NOT NULL,
            handle TEXT NOT NULL,
            rating_at_event INTEGER,
            final_place INTEGER,
            score REAL,
            PRIMARY KEY (event_date, handle)
        );
        CREATE INDEX IF NOT EXISTS idx_tt_results_handle
            ON titled_tuesday_results (handle);
        CREATE INDEX IF NOT EXISTS idx_tt_results_rating
            ON titled_tuesday_results (rating_at_event);
    """)


@MEMORY.register(7, "ai_research_cache")
def _mem_007_ai_research_cache(conn: sqlite3.Connection) -> None:
    """Sprint 7 §8: cache the AI orchestrator's research per market so repeat
    predictions across cycles don't re-call the LLM. Invalidates when the quant
    prob or feature-completeness materially changes (new data worth re-reading)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ai_research_cache (
            cache_key TEXT PRIMARY KEY,
            niche TEXT,
            market_id TEXT,
            result_json TEXT,
            created_at TEXT,
            expires_at_epoch REAL
        );
        CREATE INDEX IF NOT EXISTS idx_arc_market
            ON ai_research_cache (market_id);
    """)


@MEMORY.register(8, "capabilities")
def _mem_008_capabilities(conn: sqlite3.Connection) -> None:
    """Sprint 7 §6: the capability ledger. ``capabilities`` records what the bot
    can now do (player resolver online, TT history backfilled); ``capability_
    pending`` records markets that asked for a capability we didn't have yet, so
    we can re-evaluate them the moment it comes online."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS capabilities (
            name TEXT NOT NULL,
            niche TEXT NOT NULL,
            added_at TEXT,
            PRIMARY KEY (name, niche)
        );
        CREATE TABLE IF NOT EXISTS capability_pending (
            name TEXT NOT NULL,
            niche TEXT NOT NULL,
            market_id TEXT NOT NULL,
            requested_at TEXT,
            resolved INTEGER DEFAULT 0,
            PRIMARY KEY (name, niche, market_id)
        );
        CREATE INDEX IF NOT EXISTS idx_cap_pending
            ON capability_pending (name, niche, resolved);
    """)


@MEMORY.register(9, "enable_wal")
def _mem_009_enable_wal(conn: sqlite3.Connection) -> None:
    """Sprint 8 §1b: switch the memory database to WAL journaling so the local
    dashboard (a separate process) can read while the orchestrator writes,
    without either blocking the other. WAL is persisted in the file header, so
    this is a one-time switch. PRAGMA journal_mode cannot run inside a
    transaction, so commit any pending work first. ``:memory:`` databases keep
    their in-memory journal (WAL is meaningless without a file)."""
    conn.commit()
    conn.execute("PRAGMA journal_mode=WAL")


@MEMORY.register(10, "dashboard_commands")
def _mem_010_dashboard_commands(conn: sqlite3.Connection) -> None:
    """Sprint 8 §5a: the write-back surface for the local dashboard. The
    dashboard NEVER mutates orchestrator state directly — it inserts a row here
    and the orchestrator polls, validates, applies, and marks it (see
    ``core/orchestrator._poll_dashboard_commands``). ``system_state`` is the
    orchestrator's liveness/snapshot channel the dashboard reads for the home
    hero (last pulse, bankroll, mode, guardian, budget) — a small key→JSON store
    written by the same 10s poll."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS dashboard_commands (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            command_type TEXT NOT NULL,
            params_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            issued_at TEXT NOT NULL DEFAULT (datetime('now')),
            issued_by TEXT,
            applied_at TEXT,
            result_message TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_dashboard_commands_pending
            ON dashboard_commands(status, issued_at)
            WHERE status = 'pending';
        CREATE TABLE IF NOT EXISTS system_state (
            key TEXT PRIMARY KEY,
            value_json TEXT,
            updated_at TEXT
        );
    """)


@MEMORY.register(11, "add_player_handle_failure_columns")
def _mem_011_player_handle_failure(conn: sqlite3.Connection) -> None:
    """Sprint 8 (bootstrap auto-resume): negative-cache columns on
    player_handles so a failed handle fetch is recorded and skipped on the next
    startup's resume sweep rather than retried forever. ``fail_count`` already
    exists from migration 5; ``last_error`` is new. Idempotent — only ALTERs
    columns that are missing, never drops or recreates the table (the 8,566
    hard-earned rows must survive)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(player_handles)")}
    if "fail_count" not in cols:
        conn.execute("ALTER TABLE player_handles "
                     "ADD COLUMN fail_count INTEGER DEFAULT 0")
    if "last_error" not in cols:
        conn.execute("ALTER TABLE player_handles ADD COLUMN last_error TEXT")


@MEMORY.register(12, "player_handles_resolver_v2_columns")
def _mem_012_player_handles_resolver_v2(conn: sqlite3.Connection) -> None:
    """PlayerResolver v2: columns that let the resolver prefer cached titled
    handles and validate elite-credibility before accepting a direct lookup.

    * ``is_titled``       — 1 when the row was discovered via a titled-player
                            directory (GM/IM/FM/...). Lets the fuzzy crosswalk
                            search restrict itself to titled players.
    * ``canonical_handle``— for alias rows: the canonical handle this display
                            name maps to (so a display-name lookup is exact
                            next time).
    * ``total_games``     — total games on file for the handle, the stub-account
                            discriminator (a 1-game provisional account is not a
                            real elite player).
    * ``last_failed_at``  — when a resolve last failed, so the negative cache can
                            avoid retrying a dead name for the TTL window.

    Idempotent: only ALTERs columns that are missing, never drops or recreates
    the table (the 8,566 hard-earned titled-handle rows must survive)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(player_handles)")}
    for col, ddl in (("is_titled", "INTEGER DEFAULT 0"),
                     ("canonical_handle", "TEXT"),
                     ("total_games", "INTEGER"),
                     ("last_failed_at", "TEXT")):
        if col not in cols:
            conn.execute(
                f"ALTER TABLE player_handles ADD COLUMN {col} {ddl}")


@MEMORY.register(13, "improvement_suggestions")
def _mem_013_improvement_suggestions(conn: sqlite3.Connection) -> None:
    """Sprint 9 §5: the self-improvement layer's persistence.

    ``improvement_suggestions`` is the queue of structured findings the hourly
    auditor surfaces for human triage (keyed by a stable dedupe hash so a
    re-found issue bumps ``times_resurfaced`` instead of duplicating).
    ``audit_history`` is the audit trail of the auditor itself — every cycle's
    sample size and find/resurface/obsolete counts. ``audited_markets`` lets the
    sampler deprioritize predictions audited in the last 24h. ``web_search_usage``
    backs the per-purpose rate limits of the controlled web-search wrapper.

    All four are new tables — never touched by the live prediction pipeline."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS improvement_suggestions (
            suggestion_id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            severity INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            evidence_markets_json TEXT NOT NULL,
            evidence_summary TEXT,
            suggested_action TEXT,
            cursor_prompt_draft TEXT,
            affected_niche TEXT,
            affected_module TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            times_resurfaced INTEGER NOT NULL DEFAULT 0,
            notes_from_human TEXT,
            obsoleted_reason TEXT,
            obsoleted_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_suggestions_status_severity
            ON improvement_suggestions(status, severity DESC, times_resurfaced DESC);
        CREATE INDEX IF NOT EXISTS idx_suggestions_niche
            ON improvement_suggestions(affected_niche, status);

        CREATE TABLE IF NOT EXISTS audit_history (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            sample_size INTEGER,
            new_suggestions INTEGER,
            resurfaced INTEGER,
            obsoleted INTEGER,
            error TEXT
        );

        CREATE TABLE IF NOT EXISTS audited_markets (
            market_id TEXT NOT NULL,
            audited_at_epoch REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_audited_markets
            ON audited_markets(market_id, audited_at_epoch DESC);

        CREATE TABLE IF NOT EXISTS web_search_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            purpose TEXT NOT NULL,
            scope_key TEXT NOT NULL,
            created_at_epoch REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_web_search_usage
            ON web_search_usage(purpose, scope_key, created_at_epoch DESC);
    """)


@MEMORY.register(14, "market_decisions")
def _mem_014_market_decisions(conn: sqlite3.Connection) -> None:
    """Sprint 10 §A: the track-record table. A *decision* is the bot's official,
    point-in-time call on a market — distinct from a rolling *prediction* (which
    updates every scan). Decisions snapshot at a slower cadence (~daily), are
    IMMUTABLE once written, and the settlement poller fills in their resolution
    fields. Every decision the bot ever made on a market becomes part of the
    track record, so decision stability is itself a signal."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS market_decisions (
            decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_id TEXT NOT NULL,
            niche TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            direction TEXT NOT NULL,
            probability REAL NOT NULL,
            confidence REAL NOT NULL,
            confidence_components_json TEXT NOT NULL,
            quant_prob REAL,
            quant_model TEXT,
            ai_adjusted_prob REAL,
            ai_confidence REAL,
            ai_reasoning TEXT,
            evidence_used_json TEXT,
            web_search_calls_json TEXT,
            data_wishlist_json TEXT,
            market_state_at_decision_json TEXT,

            resolved_at TEXT,
            resolved_outcome TEXT,
            correct INTEGER,
            brier_contribution REAL,
            log_loss_contribution REAL,

            operator_notes TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_market_decisions_lookup
            ON market_decisions(niche, decided_at DESC);
        CREATE INDEX IF NOT EXISTS idx_market_decisions_market
            ON market_decisions(market_id, decided_at DESC);
        CREATE INDEX IF NOT EXISTS idx_market_decisions_resolution
            ON market_decisions(resolved_at, niche)
            WHERE resolved_at IS NOT NULL;
    """)


@MEMORY.register(15, "web_search_calls")
def _mem_015_web_search_calls(conn: sqlite3.Connection) -> None:
    """Sprint 10 §C3: per-market web-search visibility. ``web_search_usage``
    (migration 13) records only executed calls for rate-limiting; it has no query
    text, snippet, cache flag, or market linkage. This table records EVERY AI
    web_search call (cache hit OR fresh) with the market it was made for, so the
    prediction-detail 'Searches' panel can show what the AI looked up and the AI
    Activity page can compute cache hit rate / unique queries."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS web_search_calls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market_id TEXT,
            niche TEXT,
            query TEXT NOT NULL,
            purpose TEXT NOT NULL,
            cache_hit INTEGER NOT NULL DEFAULT 0,
            result_snippet TEXT,
            created_at_epoch REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_web_search_calls_market
            ON web_search_calls(market_id, created_at_epoch DESC);
        CREATE INDEX IF NOT EXISTS idx_web_search_calls_recent
            ON web_search_calls(created_at_epoch DESC);
    """)


@MEMORY.register(16, "startup_ritual")
def _mem_016_startup_ritual(conn: sqlite3.Connection) -> None:
    """Sprint 11: the startup ritual + portfolio-management persistence.

    ``startup_audits`` records every deliberate wake-up sequence (the five-step
    ritual) so the operator can see, after the fact, what the bot did to prepare
    for a session. ``capability_snapshots`` stores the capability census at each
    start/shutdown so deltas (gained/lost capabilities) can be computed across
    runs. ``portfolio_rotations`` is the audit trail of follow/unfollow churn —
    both the startup reassessment and mid-session displacements.

    The ``origin`` column on ``market_decisions`` records WHAT triggered a
    decision snapshot ('startup_ritual' | 'scheduled' | 'rotation_trigger' |
    'auditor_trigger' | 'manual'); existing rows default to 'scheduled'.
    Idempotent throughout — new tables IF NOT EXISTS, the ALTER PRAGMA-guarded."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS startup_audits (
            startup_id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            duration_seconds REAL,
            step_1_capabilities_json TEXT,
            step_2_data_sources_json TEXT,
            step_3_portfolio_json TEXT,
            step_4_decisions_json TEXT,
            step_5_audit_prime_json TEXT,
            process_pid INTEGER,
            notes TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_startup_audits_recent
            ON startup_audits(started_at DESC);

        CREATE TABLE IF NOT EXISTS capability_snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            taken_at TEXT NOT NULL,
            snapshot_json TEXT NOT NULL,
            associated_startup_id INTEGER,
            associated_shutdown_id INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_capability_snapshots_recent
            ON capability_snapshots(taken_at DESC);

        CREATE TABLE IF NOT EXISTS portfolio_rotations (
            rotation_id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL,
            niche TEXT NOT NULL,
            dropped_market_id TEXT,
            dropped_market_score REAL,
            added_market_id TEXT,
            added_market_score REAL,
            rationale TEXT,
            origin TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_portfolio_rotations_recent
            ON portfolio_rotations(occurred_at DESC);
    """)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_decisions)")}
    if "origin" not in cols:
        conn.execute("ALTER TABLE market_decisions "
                     "ADD COLUMN origin TEXT DEFAULT 'scheduled'")


@MEMORY.register(17, "sprint12_activity_and_suggestion_hygiene")
def _mem_017_sprint12(conn: sqlite3.Connection) -> None:
    """Sprint 12: live-activity + manual-suggestion-management persistence.

    ``orchestrator_state`` is the single-row table the orchestrator updates on
    every phase transition so the /activity dashboard can show what the bot is
    doing right now (idle / scanning / auditing / settling / startup). It is the
    live-status channel that ``system_state`` (a generic snapshot) is too coarse
    for — a dedicated row keeps the phase write a cheap, contention-free UPDATE.

    ``recent_errors`` is the source for the activity page's errors/warnings
    stream: a capped ring buffer of WARNING+ log records written by
    ``store/error_logging`` (rotation enforced there, not in schema).

    Three columns are added to ``improvement_suggestions`` for the manual
    suggestion-management UX: ``fixed_in_commit`` (a commit hash / PR URL the
    operator pastes when marking applied/obsolete), and ``obsoleted_by``
    ('auditor' | 'operator'). ``obsoleted_at`` already exists from migration 13,
    so it is skipped here — the ALTERs are PRAGMA-guarded and idempotent."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orchestrator_state (
            state_id INTEGER PRIMARY KEY CHECK (state_id = 1),
            phase TEXT NOT NULL,
            phase_started_at TEXT NOT NULL,
            phase_detail_json TEXT,
            last_updated_at TEXT NOT NULL
        );
        INSERT OR IGNORE INTO orchestrator_state
            (state_id, phase, phase_started_at, last_updated_at)
        VALUES (1, 'starting',
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

        CREATE TABLE IF NOT EXISTS recent_errors (
            error_id INTEGER PRIMARY KEY AUTOINCREMENT,
            occurred_at TEXT NOT NULL,
            severity TEXT NOT NULL,
            module TEXT,
            message TEXT,
            context_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_recent_errors_recent
            ON recent_errors(occurred_at DESC);
    """)
    cols = {r[1] for r in
            conn.execute("PRAGMA table_info(improvement_suggestions)")}
    for col, ddl in (("fixed_in_commit", "TEXT"),
                     ("obsoleted_at", "TEXT"),
                     ("obsoleted_by", "TEXT")):
        if col not in cols:
            conn.execute(
                f"ALTER TABLE improvement_suggestions ADD COLUMN {col} {ddl}")


@MEMORY.register(18, "niche_status")
def _mem_018_niche_status(conn: sqlite3.Connection) -> None:
    """Sprint 13 Part A: per-niche on/off toggling.

    The toggle is niche-agnostic infrastructure — chess, cs2, mlb, and every
    future niche read from this one table. A disabled niche is skipped by the
    scan/prioritize loop and the startup ritual's portfolio reassessment, but its
    already-followed markets STILL settle normally (the settlement poller never
    consults this table) so the track record is preserved.

    Seeding is deterministic: the three known niches are seeded enabled
    (idempotent INSERT OR IGNORE so a pre-existing row is never clobbered), then
    cs2 is forced disabled with its reason via a final UPDATE — so regardless of
    whether the default-enabled seed ran first, the migration always ends with
    cs2 OFF (the PandaScore free tier serves pre-CS2 2020-2023 data and the paid
    tier excludes betting use, so the niche has no usable live feed yet)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS niche_status (
            niche TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_enabled_at TEXT,
            last_disabled_at TEXT,
            disabled_reason TEXT,
            operator_notes TEXT,
            last_updated_at TEXT NOT NULL
        );

        INSERT OR IGNORE INTO niche_status
            (niche, enabled, last_enabled_at, last_updated_at)
        VALUES
            ('chess', 1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                          strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            ('cs2',   1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                          strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
            ('mlb',   1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                          strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

        UPDATE niche_status
           SET enabled = 0,
               last_disabled_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
               disabled_reason = 'PandaScore free tier returns pre-CS2 (2020-2023) data; paid tier excludes betting use; awaiting free CS2 data source.',
               last_updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
         WHERE niche = 'cs2';
    """)


@MEMORY.register(19, "decision_data_sources_consulted")
def _mem_019_data_sources_consulted(conn: sqlite3.Connection) -> None:
    """Sprint 15: provenance of the data-normalization layer on each decision.

    ``data_sources_consulted_json`` stores the canonical ``CanonicalMeta`` blocks
    (source_name + empty_reason + ...) for every normalizer a quant model touched
    while producing the decision. This makes the abstain/empty story durable, so
    the auditor's H9 heuristic can quantify per-source degradation directly from
    the track record instead of re-deriving it. Additive + PRAGMA-guarded — the
    immutable decision rows are never recreated."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_decisions)")}
    if "data_sources_consulted_json" not in cols:
        conn.execute("ALTER TABLE market_decisions "
                     "ADD COLUMN data_sources_consulted_json TEXT")


@MEMORY.register(20, "decision_bullet_reasoning")
def _mem_020_bullet_reasoning(conn: sqlite3.Connection) -> None:
    """Carry the structured bullet reasoning onto the immutable decision snapshot
    so the Standing Decision panel can render it (and refresh it on every
    re-commit): a one-line ``summary``, ``key_points_json`` reasoning bullets, and
    ``quant_flags_json`` problems the AI flagged with the quant baseline. Legacy
    rows fall back to ``ai_reasoning``. Additive + PRAGMA-guarded."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(market_decisions)")}
    for col in ("summary", "key_points_json", "quant_flags_json"):
        if col not in cols:
            conn.execute(f"ALTER TABLE market_decisions ADD COLUMN {col} TEXT")


@MEMORY.register(21, "startup_settlement_step")
def _mem_021_startup_settlement(conn: sqlite3.Connection) -> None:
    """Persist the startup ritual's settlement-reconciliation step (markets
    resolved while offline, reconciled before definitive decisions)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(startup_audits)")}
    if "step_3b_settlement_json" not in cols:
        conn.execute("ALTER TABLE startup_audits "
                     "ADD COLUMN step_3b_settlement_json TEXT")


@MEMORY.register(22, "subject_ratings")
def _mem_022_subject_ratings(conn: sqlite3.Connection) -> None:
    """Per-subject online learning: a rolling residual rating updated the instant
    a market settles (via each model's ``update_from_outcome`` hook), keyed by
    (niche, subject, market_type) so cs2 teams, mlb teams, and chess players never
    mix.

    ``rating`` is an EWMA of the realized residual (outcome − predicted_prob) for
    that subject: positive ⇒ the subject wins MORE than the model predicts (the
    model under-rates them), so the next prediction shifts their probability up;
    negative ⇒ the model over-rates them. This is the online complement to the
    batch ``market_learnings`` extraction — it closes the per-team learning loop
    that ``update_from_outcome`` was always meant to power but never did."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS subject_ratings (
            niche TEXT NOT NULL,
            subject TEXT NOT NULL,
            market_type TEXT NOT NULL,
            rating REAL NOT NULL DEFAULT 0.0,
            n INTEGER NOT NULL DEFAULT 0,
            last_updated TEXT,
            PRIMARY KEY (niche, subject, market_type)
        );
    """)


@MEMORY.register(23, "mlb_players")
def _mem_023_mlb_players(conn: sqlite3.Connection) -> None:
    """Persistent MLB player knowledge — the durable, accumulating identity +
    stats + injury crosswalk the MLB niche reads BEFORE any live lookup.

    Keyed by a normalized ``name_key`` (accent/suffix-folded) so a probable
    starter named in the schedule resolves to a stable MLB ``player_id`` once
    and is remembered. That id unlocks the official, reliable component-FIP path
    even when the schedule didn't stamp the id and FanGraphs has no row — the
    root cause of ``pitcher_adjustment=null`` on otherwise well-formed games.
    ``fip``/``era`` cache the latest season read with a freshness stamp;
    ``injury_*`` persist the last known IL/day-to-day state so a known-out
    player is still surfaced when the live ESPN feed returns empty. Niche-scoped
    by nature (MLB ids) — no other niche touches it."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mlb_players (
            name_key TEXT PRIMARY KEY,
            display_name TEXT,
            mlb_id INTEGER,
            team_id INTEGER,
            position TEXT,
            fip REAL,
            era REAL,
            stats_season INTEGER,
            stats_updated_at TEXT,
            injury_status TEXT,
            injury_detail TEXT,
            injury_updated_at TEXT,
            last_seen_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_mlb_players_mlb_id
            ON mlb_players (mlb_id);
        CREATE INDEX IF NOT EXISTS idx_mlb_players_team
            ON mlb_players (team_id);
    """)


@MEMORY.register(24, "mlb_players_external_ids")
def _mem_024_mlb_players_external_ids(conn: sqlite3.Connection) -> None:
    """Cross-source identity columns on ``mlb_players`` so a player resolves to
    the SAME person no matter which provider named them. ``mlb_id`` stays the
    hub; these hang external provider keys off it (SportsDataIO ``PlayerID``,
    The Odds API participant name, FanGraphs id) so a name seen in one feed is
    never confused with a different player in another. PRAGMA-guarded ALTERs
    keep the migration idempotent (SQLite can't do ADD COLUMN IF NOT EXISTS)."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_players)").fetchall()}
    for col in ("sportsdataio_id", "odds_api_name", "fangraphs_id"):
        if col not in existing:
            conn.execute(f"ALTER TABLE mlb_players ADD COLUMN {col} TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mlb_players_sdio "
                 "ON mlb_players (sportsdataio_id)")


@MEMORY.register(25, "api_credit_usage")
def _mem_025_api_credit_usage(conn: sqlite3.Connection) -> None:
    """Per-source, per-month metered API credit usage — the durable counter
    behind the graceful-degradation quota guard for metered feeds (The Odds API
    free tier = 500 credits/month). Keyed by ``(source, period)`` where period
    is ``YYYY-MM``; a new month is simply a new key that starts at zero, so the
    budget 'just works again' on the calendar rollover with no manual reset."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS api_credit_usage (
            source TEXT NOT NULL,
            period TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            last_remaining INTEGER,
            updated_at TEXT,
            PRIMARY KEY (source, period)
        );
    """)


@MEMORY.register(26, "mlb_players_batting")
def _mem_026_mlb_players_batting(conn: sqlite3.Connection) -> None:
    """Batter season-rate columns on ``mlb_players`` — the durable cache the
    Phase 2 player-prop models read for a hitter's home-run and hit rates.

    Phase 1 only ever stored pitcher ``fip``/``era`` here; player props need the
    batting side. ``bat_hr``/``bat_h``/``bat_ab``/``bat_pa`` are the raw season
    counting stats the prop models turn into per-PA rates (HR/PA for the
    home-run model, H/PA for the hits over/under), with ``bat_stats_season`` and
    ``bat_stats_updated_at`` carrying freshness so a stale season is refetched.
    Hangs off the same ``name_key`` hub — no second player table. PRAGMA-guarded
    ALTERs keep it idempotent (SQLite has no ADD COLUMN IF NOT EXISTS)."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_players)").fetchall()}
    int_cols = ("bat_hr", "bat_h", "bat_ab", "bat_pa", "bat_stats_season")
    for col in int_cols:
        if col not in existing:
            conn.execute(f"ALTER TABLE mlb_players ADD COLUMN {col} INTEGER")
    if "bat_stats_updated_at" not in existing:
        conn.execute(
            "ALTER TABLE mlb_players ADD COLUMN bat_stats_updated_at TEXT")


@MEMORY.register(27, "mlb_ticker_patterns")
def _mem_027_mlb_ticker_patterns(conn: sqlite3.Connection) -> None:
    """Learned Kalshi player-prop ticker structure — the durable memory behind
    'discover the format once with AI, then parse deterministically forever'.

    Kalshi's player-prop ticker layout is not known up front and cannot be
    hand-verified. The first time a prop market under a newly matched series
    can't be parsed deterministically, ``MLBPropLearner`` interprets it once via
    the cheap discovery-tier LLM and writes the result here keyed by the series
    prefix: the ``market_type`` it maps to (e.g. ``player_home_run``) and a
    ``template_json`` describing where each field (player, line) lives in the
    ticker/title/subtitle. Every later market in that series is then parsed by
    ``MLBPropInterpreter`` with zero LLM cost, and the knowledge survives
    restarts. ``confidence``/``method`` record how it was learned."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mlb_ticker_patterns (
            series_prefix TEXT PRIMARY KEY,
            market_type TEXT NOT NULL,
            template_json TEXT,
            sample_ticker TEXT,
            sample_title TEXT,
            confidence REAL,
            method TEXT,
            learned_at TEXT
        );
    """)


@MEMORY.register(28, "mlb_matchup_history")
def _mem_028_mlb_matchup_history(conn: sqlite3.Connection) -> None:
    """Per-pair player-prop matchup history — how a specific batter has fared on
    a prop against a specific opposing STARTER, and how a specific pitcher's
    strikeout prop has fared against a specific opposing TEAM (lineup).

    This is the durable 'gets smarter the more days it scans' store: every time a
    prop settles, the model's ``update_from_outcome`` hook records the result
    here keyed by (subject, opponent, opponent_kind, market_type). At the next
    prediction the matchup layer reads the accumulated pair record and the model
    shrinks its season-rate baseline toward the empirical pair hit-rate — lightly
    at first, more as the sample grows. ``games`` is the sample size, ``yes_count``
    the times the prop hit (the over / the home run); the rest is recency context
    so a stale pair can be judged. MLB-only by design (no niche column)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mlb_matchup_history (
            subject_key TEXT NOT NULL,
            opponent_key TEXT NOT NULL,
            opponent_kind TEXT NOT NULL,
            market_type TEXT NOT NULL,
            games INTEGER NOT NULL DEFAULT 0,
            yes_count INTEGER NOT NULL DEFAULT 0,
            last_line REAL,
            last_outcome_yes INTEGER,
            last_game_pk INTEGER,
            first_seen_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (subject_key, opponent_key, opponent_kind, market_type)
        );
        CREATE INDEX IF NOT EXISTS idx_mlb_matchup_subject
            ON mlb_matchup_history (subject_key, market_type);
    """)


@MEMORY.register(29, "mlb_thesis_ledger")
def _mem_029_mlb_thesis_ledger(conn: sqlite3.Connection) -> None:
    """Delivered venue-agnostic prop theses + their settled outcomes — the durable
    'which thesis TYPES actually win' store that lets the thesis generator learn.

    Every thesis the system delivers (a data-backed BACK/FADE lean on a standard
    prop) is recorded once here. After its game finals, a settlement pass reads the
    player's actual game stat and stamps ``outcome`` (1 = the thesis was right,
    0 = wrong). The generator reads the per-(market_type, side) win-rate back and
    shrinks each thesis's conviction toward its type's proven reliability — so v1
    baselines self-correct from real results rather than misleading forever.

    One row per (game_pk, player, market_type) — a thesis is delivered once per
    game. MLB-only by design (no niche column)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mlb_thesis_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_pk INTEGER,
            player TEXT NOT NULL,
            player_id INTEGER,
            market_type TEXT NOT NULL,
            line REAL,
            threshold_mode TEXT,
            side TEXT NOT NULL,
            model_prob REAL,
            baseline REAL,
            conviction REAL,
            date_ct TEXT,
            created_at TEXT,
            outcome INTEGER,
            actual_value REAL,
            settled_at TEXT,
            UNIQUE (game_pk, player, market_type)
        );
        CREATE INDEX IF NOT EXISTS idx_mlb_thesis_pending
            ON mlb_thesis_ledger (outcome, game_pk);
        CREATE INDEX IF NOT EXISTS idx_mlb_thesis_type
            ON mlb_thesis_ledger (market_type, side, outcome);
    """)


@MEMORY.register(30, "mlb_thesis_evidence")
def _mem_030_mlb_thesis_evidence(conn: sqlite3.Connection) -> None:
    """Capture the SOUL of each thesis, not just its verdict. ``evidence_json``
    stores the model's full feature stamp (the player's rate, expected value, and
    matchup factors it priced from) so every settled row reads as a complete,
    auditable story — inputs → lean → edge → outcome. The first-class columns
    (``edge``, ``confidence``, ``opposing_pitcher``, ``kalshi_market_id``) make
    that story queryable for aggregation without parsing JSON. PRAGMA-guarded
    ALTERs keep it idempotent (SQLite has no ADD COLUMN IF NOT EXISTS)."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_thesis_ledger)").fetchall()}
    for col, decl in (("evidence_json", "TEXT"), ("edge", "REAL"),
                      ("confidence", "REAL"), ("opposing_pitcher", "TEXT"),
                      ("kalshi_market_id", "TEXT")):
        if col not in existing:
            conn.execute(
                f"ALTER TABLE mlb_thesis_ledger ADD COLUMN {col} {decl}")


@MEMORY.register(31, "mlb_thesis_training_features")
def _mem_031_mlb_thesis_training_features(conn: sqlite3.Connection) -> None:
    """The complete training-feature vector behind each angle. ``evidence_json``
    captures the angle's STORY (the model's curated stamp + reasons, read by the
    auditor and dashboard); ``features_json`` captures EVERYTHING the system knew
    when it made the angle — every raw signal from every data source (Statcast
    expected stats + barrels, platoon splits, rolling form, park, weather, umpire,
    regression, injury, market consensus/staking) — so a settled row is a complete
    inputs→outcome example for eventual retraining, not just the derived factors
    the models happened to surface. PRAGMA-guarded for idempotency."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_thesis_ledger)").fetchall()}
    if "features_json" not in existing:
        conn.execute(
            "ALTER TABLE mlb_thesis_ledger ADD COLUMN features_json TEXT")


@MEMORY.register(32, "mlb_thesis_bet_outcome")
def _mem_032_mlb_thesis_bet_outcome(conn: sqlite3.Connection) -> None:
    """First-class betting columns so an angle's QUALITY is measured by money, not
    raw win rate. ``market_prob`` (the consensus implied probability of the event),
    ``edge_vs_market`` (model minus market for the side bet), and ``bet_recommended``
    (cleared the +EV bar) make realized ROI and calibration queryable in SQL — the
    honest scoreboard for asymmetric props, where a low win rate on a longshot can
    still be a winning bet. PRAGMA-guarded for idempotency."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_thesis_ledger)").fetchall()}
    for col, decl in (("market_prob", "REAL"), ("edge_vs_market", "REAL"),
                      ("bet_recommended", "INTEGER")):
        if col not in existing:
            conn.execute(
                f"ALTER TABLE mlb_thesis_ledger ADD COLUMN {col} {decl}")


@MEMORY.register(33, "mlb_angle_rejections")
def _mem_033_mlb_angle_rejections(conn: sqlite3.Connection) -> None:
    """The publish gate's audit trail — every angle the hard pre-publish gate
    suppressed, with the disqualifying reason (``scratched:*``, ``no_matched_
    game``, ``prop_type_not_offered``, ...). Lets the public track record say
    honestly "N angles suppressed for data-integrity" and gives the operator a
    durable debugging surface for what the gate is catching. UNIQUE per
    (game_pk, player, market_type, reason) so scan retries of the same game
    never double-count a rejection. MLB-only by design (no niche column)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mlb_angle_rejections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_pk INTEGER,
            player TEXT,
            player_id INTEGER,
            market_type TEXT,
            side TEXT,
            reason TEXT NOT NULL,
            date_ct TEXT,
            created_at TEXT,
            UNIQUE (game_pk, player, market_type, reason)
        );
        CREATE INDEX IF NOT EXISTS idx_mlb_angle_rejections_date
            ON mlb_angle_rejections (date_ct, reason);
    """)


@MEMORY.register(34, "output_feed_angles")
def _mem_034_output_feed_angles(conn: sqlite3.Connection) -> None:
    """The durable half of the ``output_feed`` publication contract — every
    gate-passed angle the engine ever published, append-only, with a stable
    ``angle_id`` a consumer product (Parlay Bay) can key reveal-state/billing to
    and an honest history can be rebuilt from. ``thesis_ledger_id`` references
    the mlb_thesis_ledger row that carries the full evidence + eventual settled
    outcome; ``feed_version`` pins the schema the row was published under.
    UNIQUE per (game_pk, player, market_type) mirrors the thesis ledger's
    identity, so re-publishing a game's angles is a no-op — a published angle is
    immutable. The engine writes; consumers only read."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS output_feed_angles (
            angle_id INTEGER PRIMARY KEY AUTOINCREMENT,
            feed_version INTEGER NOT NULL,
            game_pk INTEGER,
            date_ct TEXT,
            home_team TEXT,
            away_team TEXT,
            first_pitch TEXT,
            player TEXT NOT NULL,
            player_id INTEGER,
            player_team TEXT,
            market_type TEXT NOT NULL,
            bet_type_label TEXT,
            side TEXT NOT NULL,
            line REAL,
            threshold_mode TEXT,
            line_label TEXT,
            headline TEXT,
            model_prob REAL,
            confidence REAL,
            confidence_tier TEXT,
            strength TEXT,
            predictability_tier TEXT,
            predictability_score REAL,
            reasons_json TEXT,
            thesis_ledger_id INTEGER,
            validation_gated INTEGER NOT NULL DEFAULT 1,
            published_at TEXT NOT NULL,
            UNIQUE (game_pk, player, market_type)
        );
        CREATE INDEX IF NOT EXISTS idx_output_feed_angles_date
            ON output_feed_angles (date_ct);
        CREATE INDEX IF NOT EXISTS idx_output_feed_angles_game
            ON output_feed_angles (game_pk);
    """)


@MEMORY.register(35, "output_feed_market_verdict")
def _mem_035_output_feed_market_verdict(conn: sqlite3.Connection) -> None:
    """Carry the market read onto each published angle so the paid reveal can
    explain a demotion honestly: ``market_verdict`` is ``+EV`` / ``-EV`` /
    ``fair`` (or NULL when no line was available). A model-strong lean the market
    fades shows as ``strength='lean'`` with ``market_verdict='-EV'``. Additive +
    PRAGMA-guarded — published rows are immutable, never recreated."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(output_feed_angles)").fetchall()}
    if "market_verdict" not in existing:
        conn.execute("ALTER TABLE output_feed_angles ADD COLUMN market_verdict TEXT")


@MEMORY.register(36, "mlb_thesis_projection")
def _mem_036_mlb_thesis_projection(conn: sqlite3.Connection) -> None:
    """First-class projection columns on the angle ledger — the 'receipts'
    substrate. Every angle already computes its expected metric (e.g. 5.3 total
    bases) for the card; persisting it as ``expected_value``/``expected_stat``
    makes 'projected 5.3, got 3' a clean SQL read (receipts, per-type projection
    bias/accuracy) instead of a JSON parse of evidence. Additive + PRAGMA-guarded;
    old rows simply have NULLs and receipts degrade to line-only wording."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_thesis_ledger)").fetchall()}
    if "expected_value" not in existing:
        conn.execute("ALTER TABLE mlb_thesis_ledger ADD COLUMN expected_value REAL")
    if "expected_stat" not in existing:
        conn.execute("ALTER TABLE mlb_thesis_ledger ADD COLUMN expected_stat TEXT")


@MEMORY.register(37, "output_feed_results")
def _mem_037_output_feed_results(conn: sqlite3.Connection) -> None:
    """The receipts half of the output_feed contract — one immutable settled
    RESULT per published angle, keyed by the same stable ``angle_id`` the
    consumer already holds. A published angle never mutates; when its game
    finals, the engine appends the graded receipt here (projected vs actual,
    signed projection error, distance from the called line, the plain-language
    accuracy note) and the consumer joins the two by angle_id. UNIQUE(angle_id)
    + INSERT OR IGNORE keeps re-publication a no-op. The engine writes;
    consumers only read."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS output_feed_results (
            result_id INTEGER PRIMARY KEY AUTOINCREMENT,
            angle_id INTEGER NOT NULL UNIQUE,
            thesis_ledger_id INTEGER,
            game_pk INTEGER,
            date_ct TEXT,
            player TEXT,
            market_type TEXT,
            side TEXT,
            line REAL,
            line_label TEXT,
            projected REAL,
            projected_stat TEXT,
            actual REAL,
            call_hit INTEGER,
            event_hit INTEGER,
            projection_error REAL,
            cleared_by REAL,
            note TEXT,
            model_prob REAL,
            confidence REAL,
            settled_at TEXT,
            published_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_output_feed_results_game
            ON output_feed_results (game_pk);
        CREATE INDEX IF NOT EXISTS idx_output_feed_results_date
            ON output_feed_results (date_ct);
    """)


@MEMORY.register(38, "mlb_thesis_closing_line")
def _mem_038_mlb_thesis_closing_line(conn: sqlite3.Connection) -> None:
    """Closing-line grading columns on the angle ledger. ``closing_market_prob``
    is the consensus probability of the EVENT at first pitch (from the Odds API
    historical snapshot); ``clv`` is the closing-line value of OUR side — the
    side's closing probability minus its probability when we published (positive
    = the market moved toward our call after we made it, the sharpest 'was this
    a good bet' signal, independent of the one-game outcome). NULL until the
    once-daily grader reaches the row (or when no publish price existed).
    Additive + PRAGMA-guarded."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(mlb_thesis_ledger)").fetchall()}
    for col in ("closing_market_prob", "clv"):
        if col not in existing:
            conn.execute(f"ALTER TABLE mlb_thesis_ledger ADD COLUMN {col} REAL")


@MEMORY.register(39, "output_feed_angle_staging")
def _mem_039_output_feed_angle_staging(conn: sqlite3.Connection) -> None:
    """Stage/lifecycle columns on a published angle so the SAME good angle can be
    published EARLIER — honestly labelled — and mature in place.

    ``stage`` is ``preliminary`` (a lineup-independent pitcher-strikeout call
    published before lineups post) or ``final`` (the confirmed-cast call).
    ``pending_json`` lists what a preliminary angle is still waiting on
    (``confirmed_lineup``, ``market_line``); ``caveat`` is the plain-language
    banner for it. A preliminary row matures to ``final`` IN PLACE under the same
    ``angle_id`` when lineups confirm — a buyer keeps the exact angle they
    unlocked. ``invalidated`` / ``invalidated_reason`` / ``invalidated_at`` mark
    a published angle whose subject later fell out (e.g. a scratched starter), so
    a buyer is told honestly rather than left holding a dead call — buyer
    protection for the earlier publish. Additive + PRAGMA-guarded; every existing
    row is a settled ``final`` angle, so it back-fills to ``stage='final'`` and
    the consumer's v1 view is byte-for-byte unchanged for it."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(output_feed_angles)").fetchall()}
    adds = (
        ("stage", "TEXT NOT NULL DEFAULT 'final'"),
        ("pending_json", "TEXT"),
        ("caveat", "TEXT"),
        ("invalidated", "INTEGER NOT NULL DEFAULT 0"),
        ("invalidated_reason", "TEXT"),
        ("invalidated_at", "TEXT"),
    )
    for col, decl in adds:
        if col not in existing:
            conn.execute(
                f"ALTER TABLE output_feed_angles ADD COLUMN {col} {decl}")


@MEMORY.register(40, "output_feed_honest_odds")
def _mem_040_output_feed_honest_odds(conn: sqlite3.Connection) -> None:
    """Honest-odds columns on a published angle — the cream-of-the-crop upgrade.

    ``grade`` is the one shop-window verdict (``prime`` / ``solid`` / ``pass``)
    from the angle's post-market-shrink pricing + its side's settled ROI/CLV
    record. ``calibrated_prob`` is the SIDE's win probability AFTER the model
    was shrunk toward the de-vigged consensus (the number the site should show,
    not the raw model_prob). ``fair_american`` / ``book_american`` are the fair
    (no-vig) and offered American prices; ``ev_pct_offered`` is EV per unit at
    the price a bettor actually gets; ``simple_call`` is the one-line plain-
    English statement of the bet. Additive + PRAGMA-guarded; old rows read None
    (the site falls back to its current display)."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(output_feed_angles)").fetchall()}
    adds = (
        ("grade", "TEXT"),
        ("calibrated_prob", "REAL"),
        ("fair_american", "INTEGER"),
        ("book_american", "INTEGER"),
        ("ev_pct_offered", "REAL"),
        ("simple_call", "TEXT"),
    )
    for col, decl in adds:
        if col not in existing:
            conn.execute(
                f"ALTER TABLE output_feed_angles ADD COLUMN {col} {decl}")


@MEMORY.register(41, "output_feed_pickem_lens")
def _mem_041_output_feed_pickem_lens(conn: sqlite3.Connection) -> None:
    """Pick'em-lens columns on a published angle — the probability view for
    fixed-multiplier apps (Chalkboard / PrizePicks / Underdog).

    ``pickem_tier`` (``top`` / ``good`` / ``thin`` / ``skip``) grades the leg by
    how likely our called side is to hit — the calibrated probability judged for
    a pick'em app, where the sportsbook price is irrelevant. ``pickem_call`` is
    the plain 'X% to hit · top pick' one-liner the site leads with. Additive +
    PRAGMA-guarded; old rows read None (the site falls back to its odds view)."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(output_feed_angles)").fetchall()}
    for col in ("pickem_tier", "pickem_call"):
        if col not in existing:
            conn.execute(
                f"ALTER TABLE output_feed_angles ADD COLUMN {col} TEXT")


@MEMORY.register(42, "output_feed_sport_column")
def _mem_042_output_feed_sport(conn: sqlite3.Connection) -> None:
    """``sport`` on every published angle and receipt — the multi-sport seam.

    The feed contract was implicitly MLB; the basketball (WNBA-first) expansion
    tags each row with its sport so one consumer site can filter per sport
    (``?sport=``) and the two ledgers can never blur. Additive + PRAGMA-guarded;
    every existing row backfills to ``'mlb'``, so the v1 consumer's view of the
    current feed is byte-for-byte unchanged."""
    for table in ("output_feed_angles", "output_feed_results"):
        existing = {row[1] for row in
                    conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "sport" not in existing:
            conn.execute(f"ALTER TABLE {table} "
                         f"ADD COLUMN sport TEXT NOT NULL DEFAULT 'mlb'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_output_feed_angles_sport "
                 "ON output_feed_angles (sport, date_ct)")


@MEMORY.register(43, "wnba_thesis_tables")
def _mem_043_wnba_thesis_tables(conn: sqlite3.Connection) -> None:
    """The WNBA's OWN graded ledger + gate-rejection tables — byte-for-byte
    mirrors of the MLB pair, served by the same sport-parameterized ThesisRepo.

    Per-sport tables (not a sport column on the MLB ledger) so each sport's
    track record — the fuel for calibration, baselines, ROI/CLV learning, and
    market-shrink trust — is isolated by construction: a cold-start WNBA can
    never dilute MLB's settled history, and the NBA copy later gets its own
    fresh pair the same way."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS wnba_thesis_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_pk INTEGER,
            player TEXT NOT NULL,
            player_id INTEGER,
            market_type TEXT NOT NULL,
            line REAL,
            threshold_mode TEXT,
            side TEXT NOT NULL,
            model_prob REAL,
            baseline REAL,
            conviction REAL,
            date_ct TEXT,
            created_at TEXT,
            outcome INTEGER,
            actual_value REAL,
            settled_at TEXT,
            evidence_json TEXT,
            edge REAL,
            confidence REAL,
            opposing_pitcher TEXT,
            kalshi_market_id TEXT,
            features_json TEXT,
            market_prob REAL,
            edge_vs_market REAL,
            bet_recommended INTEGER,
            expected_value REAL,
            expected_stat TEXT,
            closing_market_prob REAL,
            clv REAL,
            UNIQUE (game_pk, player, market_type)
        );
        CREATE INDEX IF NOT EXISTS idx_wnba_thesis_pending
            ON wnba_thesis_ledger (outcome, game_pk);
        CREATE INDEX IF NOT EXISTS idx_wnba_thesis_type
            ON wnba_thesis_ledger (market_type, side, outcome);
        CREATE TABLE IF NOT EXISTS wnba_angle_rejections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_pk INTEGER,
            player TEXT,
            player_id INTEGER,
            market_type TEXT,
            side TEXT,
            reason TEXT NOT NULL,
            date_ct TEXT,
            created_at TEXT,
            UNIQUE (game_pk, player, market_type, reason)
        );
        CREATE INDEX IF NOT EXISTS idx_wnba_angle_rejections_date
            ON wnba_angle_rejections (date_ct, reason);
    """)


@MEMORY.register(44, "wnba_players_identity")
def _mem_044_wnba_players(conn: sqlite3.Connection) -> None:
    """WNBA player identity — the basketball sport's identity spine, keyed by
    ESPN athlete id, with the normalized-name lookup the odds join uses.
    Deliberately NOT the mlb_players schema (that table is batting-stat-shaped);
    basketball keys per-game rates off live game logs, so identity is all that
    persists. The NBA later gets its own mirror (nba_players)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS wnba_players (
            player_id INTEGER PRIMARY KEY,
            name_key TEXT NOT NULL,
            display_name TEXT NOT NULL,
            team_id INTEGER,
            position TEXT,
            status TEXT,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_wnba_players_name
            ON wnba_players (name_key);
        CREATE INDEX IF NOT EXISTS idx_wnba_players_team
            ON wnba_players (team_id);
    """)


@MEMORY.register(45, "angle_line_move_and_hit_rate")
def _mem_045_line_move_hit_rate(conn: sqlite3.Connection) -> None:
    """Two trust signals on a published angle (both sports).

    ``line_move`` — the signed market move between the preliminary publish and
    its final maturation, oriented to OUR side (positive = the market moved
    toward the call after we made it: the live steam read, the pre-game cousin
    of CLV). Computed by the repo at maturation; NULL for never-preliminary
    rows. ``recent_hit_rate`` — 'cleared in 7 of last 10' vs this line from the
    player's own recent games: display + a training feature, never a
    probability input. Additive + PRAGMA-guarded."""
    existing = {row[1] for row in
                conn.execute("PRAGMA table_info(output_feed_angles)").fetchall()}
    adds = (("line_move", "REAL"), ("recent_hit_rate", "TEXT"),
            # The market's event probability at each publish — what line_move
            # is measured from (the ledger had it; the angle row now keeps its
            # own copy so the move is computable at maturation).
            ("market_prob", "REAL"))
    for col, decl in adds:
        if col not in existing:
            conn.execute(
                f"ALTER TABLE output_feed_angles ADD COLUMN {col} {decl}")


@MEMORY.register(46, "thesis_model_epoch")
def _mem_046_thesis_model_epoch(conn: sqlite3.Connection) -> None:
    """Epoch-tag the thesis ledgers so the learning loops train on the RIGHT
    data forever. A material modeling change (new factors, a fixed pricing
    bug) starts a new epoch; calibration shifts, market-shrink trust weights,
    and bet-priority tilts then learn only from rows the CURRENT engine
    produced — yesterday's fix never fights last week's learned corrections.
    NULL means epoch 1 (everything recorded before tagging existed). Additive
    + PRAGMA-guarded, both sports' ledgers."""
    for table in ("mlb_thesis_ledger", "wnba_thesis_ledger"):
        existing = {row[1] for row in
                    conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if existing and "model_epoch" not in existing:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN model_epoch INTEGER")


@MEMORY.register(47, "epoch2_feed_surfaces")
def _mem_047_epoch2_feed_surfaces(conn: sqlite3.Connection) -> None:
    """Additive site surfaces for the epoch-2 model (v1 feed contract unchanged):

    output_feed_angles — ``evidence_json`` (the curated typed factor object the
    'why' chips + expand read, and drivers are derived from), ``model_epoch``
    (which model produced the row), ``firmed_at`` (when a real price first
    calibrated it — a freshness stamp).

    output_feed_results — ``grade`` + ``pickem_tier`` (segment settled
    performance by conviction) and ``model_epoch`` (scope recaps to an epoch).

    both thesis ledgers — ``grade`` + ``pickem_tier`` so the track-record
    aggregates can bucket settled outcomes by conviction (model_epoch was added
    in migration 46). All ALTERs additive + PRAGMA-guarded."""
    def _add(table: str, cols: tuple) -> None:
        existing = {row[1] for row in
                    conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if not existing:
            return
        for col, decl in cols:
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    _add("output_feed_angles", (("evidence_json", "TEXT"),
                                ("model_epoch", "INTEGER"),
                                ("firmed_at", "TEXT")))
    _add("output_feed_results", (("grade", "TEXT"), ("pickem_tier", "TEXT"),
                                 ("model_epoch", "INTEGER")))
    for table in ("mlb_thesis_ledger", "wnba_thesis_ledger"):
        _add(table, (("grade", "TEXT"), ("pickem_tier", "TEXT")))


# ======================================================================
# Ledger database (append-only audit trail)
# ======================================================================
LEDGER = Migrations("ledger")

@LEDGER.register(1, "initial_schema")
def _led_001_initial(conn: sqlite3.Connection) -> None:
    """Sprint 1-5 ledger tables."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS predictions (
            prediction_id TEXT PRIMARY KEY,
            niche TEXT NOT NULL,
            market_id TEXT NOT NULL,
            venue TEXT NOT NULL,
            quant_prob REAL NOT NULL,
            final_prob REAL NOT NULL,
            confidence REAL,
            model_name TEXT,
            features_json TEXT,
            rationale TEXT,
            data_as_of REAL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_adjustments (
            prediction_id TEXT PRIMARY KEY REFERENCES predictions(prediction_id),
            requested_prob REAL,
            applied_prob REAL NOT NULL,
            vetoed INTEGER NOT NULL,
            clamped INTEGER NOT NULL,
            confidence REAL,
            rationale TEXT,
            data_requests INTEGER,
            model TEXT,
            error TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bet_intents (
            intent_id TEXT PRIMARY KEY,
            prediction_id TEXT REFERENCES predictions(prediction_id),
            niche TEXT, market_id TEXT, venue TEXT,
            side TEXT, order_type TEXT, limit_price REAL,
            contracts INTEGER, stake_usd REAL,
            model_prob REAL, market_implied_prob REAL,
            expected_edge REAL, fee_per_contract REAL,
            guardian_approved INTEGER,
            guardian_reason TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            intent_id TEXT,
            market_id TEXT, venue TEXT, side TEXT, order_type TEXT,
            quantity INTEGER, limit_price REAL, status TEXT,
            filled_quantity INTEGER,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fills (
            fill_id TEXT PRIMARY KEY,
            order_id TEXT, market_id TEXT, venue TEXT, side TEXT,
            quantity INTEGER, price REAL, fee REAL, is_maker INTEGER,
            filled_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS outcomes (
            market_id TEXT PRIMARY KEY,
            venue TEXT,
            outcome_yes INTEGER NOT NULL,
            settled_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS guardian_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            detail_json TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS source_health (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            healthy INTEGER NOT NULL,
            latency_ms REAL,
            detail TEXT,
            checked_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_predictions_market ON predictions(market_id);
        CREATE INDEX IF NOT EXISTS idx_predictions_niche ON predictions(niche, created_at);
        CREATE INDEX IF NOT EXISTS idx_fills_market ON fills(market_id);
        CREATE INDEX IF NOT EXISTS idx_intents_market ON bet_intents(market_id);
    """)


@LEDGER.register(2, "rename_esports_to_cs2")
def _led_002_rename_cs2(conn: sqlite3.Connection) -> None:
    """Rename niche='esports' to niche='cs2' in the niche-bearing ledger tables."""
    for table in _LEDGER_NICHE_TABLES:
        conn.execute(f"UPDATE {table} SET niche='cs2' WHERE niche='esports'")


@LEDGER.register(3, "enable_wal")
def _led_003_enable_wal(conn: sqlite3.Connection) -> None:
    """Sprint 8 §1b: switch the ledger database to WAL journaling so the local
    dashboard can read it concurrently with the orchestrator's appends. One-time,
    persisted in the file header (see the memory equivalent in migration 9)."""
    conn.commit()
    conn.execute("PRAGMA journal_mode=WAL")


@LEDGER.register(4, "decision_evidence_columns")
def _led_004_decision_evidence(conn: sqlite3.Connection) -> None:
    """Sprint 10 §A: persist the qualitative evidence a decision snapshot needs.

    The quant's objective confidence breakdown and the prediction's decline
    reason were Prediction attributes that never reached the ledger; the AI's
    plain-English reasoning, the evidence it cited, and its data wishlist lived
    only on the in-memory AIAdjustment. The 6-hourly decision committer runs
    decoupled from the scan, so it can only snapshot what's persisted — these
    columns make 'the evidence the system used to pick its side' durable.
    Idempotent: only ALTERs columns that are missing."""
    pred_cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)")}
    for col in ("confidence_components_json", "decline_reason"):
        if col not in pred_cols:
            conn.execute(f"ALTER TABLE predictions ADD COLUMN {col} TEXT")
    adj_cols = {r[1] for r in conn.execute("PRAGMA table_info(ai_adjustments)")}
    for col in ("evidence_used_json", "data_wishlist_json", "reasoning_human"):
        if col not in adj_cols:
            conn.execute(f"ALTER TABLE ai_adjustments ADD COLUMN {col} TEXT")


@LEDGER.register(5, "prediction_data_sources_consulted")
def _led_005_data_sources_consulted(conn: sqlite3.Connection) -> None:
    """Sprint 15: carry the data-normalization provenance on the prediction so it
    survives to the decoupled decision committer (which builds its snapshot from
    the ledger, not the live scan). ``data_sources_consulted_json`` holds the
    canonical ``CanonicalMeta`` dicts for the normalizers the quant model
    consulted. Additive + PRAGMA-guarded."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)")}
    if "data_sources_consulted_json" not in cols:
        conn.execute("ALTER TABLE predictions "
                     "ADD COLUMN data_sources_consulted_json TEXT")


@LEDGER.register(6, "ai_adjustment_bullet_reasoning")
def _led_006_bullet_reasoning(conn: sqlite3.Connection) -> None:
    """Structured, human-readable reasoning on the AI adjustment: a one-line
    ``summary``, the reasoning as ``key_points_json`` bullets, and a separate
    ``quant_flags_json`` list of problems the AI detected with the quant baseline.
    These replace the free-prose ``reasoning_human`` paragraph on the dashboard
    (legacy rows fall back to it). Additive + PRAGMA-guarded."""
    adj_cols = {r[1] for r in conn.execute("PRAGMA table_info(ai_adjustments)")}
    for col in ("summary", "key_points_json", "quant_flags_json"):
        if col not in adj_cols:
            conn.execute(f"ALTER TABLE ai_adjustments ADD COLUMN {col} TEXT")

@MEMORY.register(48, "epl_thesis_tables")
def _mem_048_epl_thesis_tables(conn: sqlite3.Connection) -> None:
    """The Premier League's OWN graded ledger + gate-rejection + identity
    tables — the third sport's isolated track record, served by the same
    sport-parameterized repos.

    Per-sport tables (never a sport column on a shared ledger) so each sport's
    settled history — the fuel for calibration, baselines, ROI/CLV learning,
    the proven-negative side blacklist, and market-shrink trust — is isolated
    by construction: a cold-start EPL can never dilute MLB's or the WNBA's.
    Columns mirror the existing pair exactly (including the epoch-2 surfaces
    added by 46/47) so every shared read works unchanged; ``opposing_pitcher``
    rides along unused rather than forking the repo's column list."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS epl_thesis_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_pk INTEGER,
            player TEXT NOT NULL,
            player_id INTEGER,
            market_type TEXT NOT NULL,
            line REAL,
            threshold_mode TEXT,
            side TEXT NOT NULL,
            model_prob REAL,
            baseline REAL,
            conviction REAL,
            date_ct TEXT,
            created_at TEXT,
            outcome INTEGER,
            actual_value REAL,
            settled_at TEXT,
            evidence_json TEXT,
            edge REAL,
            confidence REAL,
            opposing_pitcher TEXT,
            kalshi_market_id TEXT,
            features_json TEXT,
            market_prob REAL,
            edge_vs_market REAL,
            bet_recommended INTEGER,
            expected_value REAL,
            expected_stat TEXT,
            closing_market_prob REAL,
            clv REAL,
            model_epoch INTEGER,
            grade TEXT,
            pickem_tier TEXT,
            UNIQUE (game_pk, player, market_type)
        );
        CREATE INDEX IF NOT EXISTS idx_epl_thesis_pending
            ON epl_thesis_ledger (outcome, game_pk);
        CREATE INDEX IF NOT EXISTS idx_epl_thesis_type
            ON epl_thesis_ledger (market_type, side, outcome);
        CREATE TABLE IF NOT EXISTS epl_angle_rejections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_pk INTEGER,
            player TEXT,
            player_id INTEGER,
            market_type TEXT,
            side TEXT,
            reason TEXT NOT NULL,
            date_ct TEXT,
            created_at TEXT,
            UNIQUE (game_pk, player, market_type, reason)
        );
        CREATE INDEX IF NOT EXISTS idx_epl_angle_rejections_date
            ON epl_angle_rejections (date_ct, reason);
        CREATE TABLE IF NOT EXISTS epl_players (
            player_id INTEGER PRIMARY KEY,
            name_key TEXT NOT NULL,
            display_name TEXT NOT NULL,
            team_id INTEGER,
            position TEXT,
            status TEXT,
            fpl_id INTEGER,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_epl_players_name
            ON epl_players (name_key);
        CREATE INDEX IF NOT EXISTS idx_epl_players_fpl
            ON epl_players (fpl_id);
    """)
