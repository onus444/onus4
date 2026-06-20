# MLB Final Stretch — Implementation Report

Scope: audit + fix prior MLB prop work, then implement the 7 approved gap-fillers
under single-responsibility architecture (one module per concern, one composer
seam, dumb orchestrator/dashboard pumps). No chess/cs2 changes. The audit-package
import boundary (`audit/` imports no niche code) is preserved and verified.

**Test status:** `pytest -q` → **1047 passed, 1 skipped, 1 pre-existing failure**
(`tests/test_orchestrator_phase_publishing.py::test_scan_niche_heartbeats_per_market`
makes a live Kalshi HTTP call → 403 in this sandbox; failing identically at
baseline, unrelated to MLB). MLB subset: **all green** (+77 new tests added).

---

## CAN / CANNOT / PARTIAL — the 7 items (+ pitch-mix, in-game reprice)

| # | Item | Verdict | Notes |
|---|------|---------|-------|
| 1 | Post-settlement prop audit | **CAN** | Box-score check via `get_game_lineup(matched_game_pk)`; flags subject-not-in-box-score / no-game / no-player. Findings persist to `system_state`; auditor surfaces them. |
| 2 | Doubleheader-safe resolution | **CAN** | `game_disambiguation.py` picks one game by ticker date → opponent → game_num → closest start; abstains (`ambiguous_game`) when nothing separates two same-teams games. |
| 3 | In-game re-price (live state) | **PARTIAL (v1)** | Inning + starter pitch-count bucket + pitching-change + score folded into the reprice fingerprint. Pitch-count/inning/pitcher-change = CAN; full pitch-sequence modeling out of scope (documented). |
| 4 | Pitch-mix / pitch-level modeling | **PARTIAL** | Real arsenal ingestion added (`get_pitcher_arsenal`, `get_batter_pitch_type_rates`); `pitch_mix.py` computes usage-weighted whiff factors. pybaseball arsenal pulls are best-effort and degrade to `{}` (no fabricated edge) — see fallback table below. |
| 5 | Prop-type calibration tables | **CAN (no-op until sample)** | Per-type Brier tracks from settled decisions; learned rolling-blend weight per type, gated by `mlb_calibration_min_sample`. With n=0 it returns the documented prior (no-op). |
| 6 | Edge vs Kalshi line on dashboard | **CAN** | `edge_display.py` (pure math) computes implied prob + net edge on the chosen side from the last recorded price; surfaced on actionable cards. |
| 7 | Trade/roster freshness | **PARTIAL** | `roster_context.py` overrides the stale store team with today's confirmed-lineup team (the authority on game day). Full 40-man sync not added (no endpoint); minimum-viable lineup override implemented as specified. |

---

## Prior-work audit results (pass/fail)

| Area | Finding | Action |
|------|---------|--------|
| Weather fingerprint never fired | **FAIL → FIXED** | `prop_game._common_game_patch` now stamps `home_team_id`/`away_team_id`/names; `game_signals._weather_sig` reads `home_team_id`. |
| `matched_game_pk` not persisted to followed metadata | **FAIL → FIXED** | New `MarketsRepo.merge_market_metadata`; orchestrator `_persist_resolution_metadata` merges a resolution whitelist from `prediction.features` after each predict. Validation patch now carries home/away ids + game_datetime so the stamp is self-contained. |
| Dashboard imports niche code (`board_intel`) | **FAIL → FIXED** | Moved `enrichment_bullets_from_features` to `dashboard/data/mlb_board_format.py`; reader + test updated. `board_intel.py` keeps only niche-side formatters. Verified: dashboard reader imports no niche code. |
| `build_validation_patch` called twice in `predict` | **FAIL → FIXED** | Computed once against the fully-enriched meta; reused for both model context and `prediction.features`. |
| `validation.py` untested; 4/6 heuristics untested | **FAIL → FIXED** | `test_validation.py` (10 tests, every flag branch); discovery/settlement heuristics tested. |
| Audit sampler wires `niche_registry` | **PASS** | `_niche_audit_findings` already delegates to `niche.audit_heuristics` without importing niche code — confirmed correct, no change needed. |
| `statcast_whiff_pct` fetched-but-unused | **FIXED** | Wired into `_pitcher_k_factor` (CSW → whiff → K% fallback chain). |
| Live board grouping matches `resolve_prop_game` | **PASS** | `live_board._match_game_pk` reuses `resolve_prop_game` (now DH-safe) — inherits the fix automatically. |

---

## SRA module map (one concern per file)

**Created (niche):** `game_disambiguation.py`, `roster_context.py`, `live_state.py`,
`pitch_mix.py`, `calibration.py`, `edge_display.py`, `settlement_audit.py`,
`discovery_audit.py`, `prop_ticker_patterns.py`.
**Created (dashboard):** `dashboard/data/mlb_board_format.py`.

**Data sources (dumb pipes only):**
- `mlb_stats_api.py`: `+get_game_live_state` (live feed parse), `+game_num`/`doubleheader` in the normalized schedule.
- `pybaseball_source.py`: `+get_pitcher_arsenal`, `+get_batter_pitch_type_rates` (best-effort, cached).

**Composer seam:** `prop_enrichment.py` is still the sole enrichment composer
(added `pitch_mix` + `live_state` layers).

**Store:** `markets.py` `+merge_market_metadata`, `+get_latest_prediction` (+facade).

**Orchestrator/poller (dumb pumps):** `_persist_resolution_metadata` (resolution
write-back); `_post_settlement_audit` (niche-agnostic hook, default no-op on base).

---

## Pitch-mix data table (#4)

| Field | Source function | Cache TTL | Fallback |
|-------|-----------------|-----------|----------|
| `pitch_mix_k_factor` | `pitch_mix._pitcher_pitch_mix` ← `get_pitcher_arsenal` | `pybaseball_cache_player_stats_seconds` (6h) | `{}` (no stamp) when arsenal empty |
| `pitch_mix_arsenal_whiff` | usage-weighted whiff of arsenal | 6h | omitted |
| `pitch_mix_hr_factor` / `pitch_mix_hits_factor` | `_batter_pitch_mix` ← arsenal ∩ `get_batter_pitch_type_rates` | 6h | `{}` unless BOTH sources present |

**Honest limitation:** the pybaseball Statcast-arsenal functions vary by version
and are not installed/exercised in this sandbox, so in production these return
`{}` until the library + season data are available. The matchup math is fully
unit-tested with injected arsenal dicts; the ingestion degrades silently (no
`pitch_mix` enrichment is stamped — it is NOT presented as aggregate-only edge).

---

## Config keys added (`config/global_config.py`)

- `mlb_live_reprice_enabled = True` — fold live inning/pitch-count/pitching-change/score into the reprice fingerprint while LIVE.
- `mlb_live_state_cache_seconds = 45` — live-feed cache TTL.
- `mlb_pitch_mix_enabled = True`
- `mlb_calibration_min_sample = 20` — min settled sample before a learned blend weight overrides the default.
- `mlb_blend_weight_strikeouts / _hr / _hits = None` — operator pins (override the learned weight when set).

---

## Operator notes

**Dashboard edge.** Actionable prop cards now show `model %`, `market %` (implied
from the last recorded price midpoint), and a signed `edge` on the side actually
being taken (YES: model−implied; NO: implied−model). Absent prices omit the row.

**When in-game reprice fires.** Only while a game is LIVE and
`mlb_live_reprice_enabled` is on: a new inning, the starter crossing a 15-pitch
bucket, a pitching change (current pitcher id moves), or a score swing re-queues
the prop. Highest ROI for K-overs — a quick hook caps further strikeouts; the
strikeout model also reads `subject_pitcher_removed` when its own pitcher is
pulled. (The fingerprint score is stored as a list, not a tuple — a tuple would
JSON-round-trip to a list and read as a spurious change every cycle; bug found
and fixed during integration.)

**When doubleheader disambiguation abstains.** When two same-teams games remain
and neither the ticker time, an explicit game number, nor the closest-start
heuristic separates them, `resolve_prop_game` returns no game and the niche skips
the market (never guesses). With a ticker `game_time_utc` (or `game_number`) the
correct game of a split DH resolves deterministically.

---

## Discovery coverage (honest)

`prop_ticker_patterns.py` deterministically parses known prop series prefixes with
**zero LLM** (KXMLBHR/HOMERUN → HR, KXMLBHITS → hits, KXMLBSO/PITCHK/STRIKEOUTS/KS
→ strikeouts) — the prefixes attested in the test catalog. Unknown series still
fall through to the LLM learner (which caches positive/negative verdicts).
`SERIES_ALLOWLIST` was deliberately **not** seeded with speculative prefixes: the
live Kalshi prop catalog isn't documented, and seeding the fallback full-catalog
scan with guesses risks claiming non-prop markets. The deterministic parser is
the safer mechanism (it only stamps when a prefix shape is known) and is the
documented coverage surface. `discovery_audit.py` surfaces followed markets that
never classified, `parse_incomplete` props, props missing a subject, and an
oversized negative cache. **Coverage is not claimed at 100%** — unknown series
remain LLM-gated by design.

---

## Deviations from the prompt (each an improvement, with evidence)

1. **No `SERIES_ALLOWLIST` seeding; added a deterministic prefix parser instead.**
   Evidence: the prompt itself says "Do not claim 100% if Kalshi catalog has
   unknown series." Seeding the allowlist drives the fallback *full-catalog* scan
   (`claim_markets`) to claim by prefix, which would claim non-prop markets under
   a guessed prefix. The deterministic parser only stamps metadata when a prefix
   shape is actually known and leaves unknown series to the LLM learner — same
   "parse known shapes for free" goal, lower false-claim risk. Tested in
   `test_discovery_hardening.py`.

2. **Settlement-audit findings flow through `system_state`, not direct Suggestion
   emission from the settlement path.** Evidence: the audit-package rule forbids
   niche box-score I/O inside `audit/`, and Suggestions are the auditor's
   currency. The settlement hook (niche side) does the box-score check and
   persists a bounded log; `audit_checks` (niche side) reads that log and emits
   the Suggestion. This keeps `audit/` clean and the settlement path fast/
   non-blocking, while still delivering "audit suggestions … when player wasn't
   in box score." Verified end-to-end in `test_settlement_audit.py`.

3. **Validation patch extended with `home_team_id`/`away_team_id`/`game_datetime`.**
   Evidence: persistence (#prior-fix) and off-slate auditing both need the full
   game association in `prediction.features`; without it the orchestrator
   couldn't write `home_team_id` back (weather reprice) from features alone.

4. **`max_predictions_per_cycle["mlb"]` was left at its configured value.**
   Evidence: raising the pricing cap is an operations/budget tuning decision, not
   a correctness fix, and changing it risks LLM-budget regressions in unrelated
   flows. The discovery/parse hardening (the actual silent-drop risk) is fixed;
   the cap is a config the operator owns.

---

## Files changed

**New niche modules:** game_disambiguation, roster_context, live_state, pitch_mix,
calibration, edge_display, settlement_audit, discovery_audit, prop_ticker_patterns.
**New dashboard module:** mlb_board_format.
**Edited:** niches/mlb/{prop_game, slate, niche, validation, game_signals, reprice,
prop_enrichment, statcast_enrichment, prop_interpreter, discovery, audit_checks,
board_intel, live_board}, niches/mlb/models/{pitcher_strikeouts, player_hits,
player_home_run}, niches/base.py, data_sources/{mlb_stats_api, pybaseball_source},
store/repos/markets.py, store/market_memory.py, core/{orchestrator,
settlement_poller}, config/global_config.py, dashboard/data/mlb_live_reader.py,
dashboard/templates/components/mlb_games_board.html.
**New tests:** test_game_disambiguation, test_roster_context, test_validation,
test_metadata_persistence, test_discovery_hardening, test_live_state, test_pitch_mix,
test_edge_display, test_calibration, test_settlement_audit (+ edits to
test_board_intel, test_live_board).

---

# Addendum — Real-catalog alignment + 2 new prop models (post-diagnostic)

`scripts/diagnose_mlb_prop_tickers.py` against the LIVE Kalshi catalog (10,970
series; 158 MLB) revealed the niche modeled the right *concepts* but not the right
*tickers/format*, and that two high-value series were unmodeled. Fixes:

**Discovery was the reason for `0 predictions`** (not "no markets"):
- Every prop series was `verdict=hint` → LLM-gated; with credits out, nothing
  claimed. **Seeded `SERIES_ALLOWLIST`** with the confirmed daily player-prop
  series so they claim with **zero LLM**: `KXMLBKS` (K), `KXMLBHR` (HR),
  `KXMLBHIT` (hits), `KXMLBTB` (total bases), `KXMLBHRR` (H+R+RBI).
- **Tightened `KEYWORD_HINTS`** (broad `player`/`hits`/`pitcher` matched ~150
  series and swamped the LLM) and **denylisted** the non-player MLB series
  (totals, spreads, F5, RFI, extras).
- **Fixed the LLM batch truncation**: `llm_match_max_markets_per_batch` 100 → 25
  so a forced tool_use classification fits in `ai_max_tokens` (was the
  `classified 0/293` symptom).

**Format/semantics bugs that would have mispriced every prop:**
- **Prefix mismatch** — parser had `KXMLBHITS`; real series is `KXMLBHIT`. Map
  now keyed on the confirmed prefixes (old guesses kept as aliases).
- **Subtitle format** — real quote is `"Player Name: N+"`. Parser now splits on
  `:` (player) and reads the integer (line); previously it captured
  `"Ian Seymour: 9+"` as the player name.
- **"N+" = at-least-N, not over-a-line** — added `poisson_at_least` +
  `prob_for_threshold(lam, threshold, mode)` to `models/poisson.py` (one shared,
  tested seam). All count models now price `P(X ≥ N)` for Kalshi `N+`; the HR
  model generalised from P(≥1) to P(≥N) so it can price `2+`. Without this every
  over was underpriced by one whole event.

**Two new models (SRA — one file each, no god object):**
- `models/player_total_bases.py` (`KXMLBTB`, 444 markets/day)
- `models/player_hits_runs_rbis.py` (`KXMLBHRR`, 554 markets/day)
- Backed by a focused `MLBPlayerKnowledge.batter_counting_profile` (live read,
  **no `mlb_players` schema change**) + `R`/`RBI` added to the
  `mlb_stats_api` batter line (dumb-pipe). Registered in `_TYPE_TO_MODEL` +
  `self.models`; labels, outcome clauses, and the researcher prompt extended.

**Operator action required (one-time, on your machine):** the legacy `KXMLBGAME`
game-winner rows pre-date the prop switch; they're not re-claimed (denylisted)
but linger in `discovered_markets` and keep settling. Clear them with
`python cli.py wipe-niche --niche mlb --yes` (stop the bot first). After the wipe,
discovery re-populates with the allowlisted prop series and the Game-Winner cards
+ Discord settlements stop.

**Honest limitations of the new models:** total bases and H+R+RBI are modeled as
Poisson on the expected count — mildly under-dispersed for TB (one swing = 4) and
for the correlated H+R+RBI sum; the per-prop-type calibration track (#5) corrects
systematic bias as settlements accrue. Rolling-form blending for these two types
is stubbed (reads `rolling_tb_rate`/`rolling_hrr_rate` if present) but not yet
populated — a clean future extension.

## Known remaining limitations

- Pitch-mix returns `{}` in this environment (pybaseball arsenal not installed);
  factors apply only once real Savant arsenal data is available.
- Calibration overrides are no-ops until ≥ `mlb_calibration_min_sample` settled
  decisions per prop type exist.
- Live-state reprice is v1 (count/inning/pitcher/score) — no pitch-sequence model.
- Roster freshness uses the lineup card (game-day authority) only; no 40-man sync.
- `_build_context` recomputes calibration overrides per call (one indexed query);
  acceptable, but a per-scan memo is a future optimization.
