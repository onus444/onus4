# EPL — the third sport: Premier League player props

*Phase plan (E0–E6). Status: **BUILT** (E0–E5 complete; E6 is matchday
itself). The sport is registered, scanning, and silent until kickoff
2026-08-21. Readiness report + the site prompt: `docs/epl_readiness.md`.*

## E0 RESULTS — the live probe, 2026-07-25 (27 days to kickoff)

Run: `python scripts/probe_epl_data.py --date 20260815 --odds` on Railway.

| Question | Answer |
|---|---|
| **Season start** | **2026-08-21**, not 08-15 (my guess was wrong). FPL GW1 deadline `2026-08-21T17:30Z`; first kickoff `19:00Z`. **27 days.** |
| **FPL API** | ✅ **Fully verified.** 558 players · 20 teams · 38 gameweeks · 380 fixtures. `element fields required by the model: ALL PRESENT`. Haaland reads xG 25.50 / xA 2.67 / 2953 min / status `a` — **last season's per-90 priors are available RIGHT NOW**, which is exactly what the cold start needs. Per-GW history is (correctly) empty until GW1 plays; `history_past` carries 4 seasons. |
| **Odds API `soccer_epl`** | ✅ **Board already live**: 10 events. `h2h outcomes: 3 → 3-WAY CONFIRMED` (FanDuel: Arsenal 1.13 / Coventry 16.0 / **Draw 7.0**). The game-script extension (E2) is therefore real and buildable. Credits: 12,304 used / **7,696 remaining**. |
| **Player props** | ⏳ **All five keys returned "not offered"** — read 27 days pre-kickoff. Books post player props ~match week, so this is preseason, **not** evidence of no coverage. **The menu freeze is deferred to a re-run on match week (~Aug 19–21).** |
| **ESPN box shape** | ⏳ Unverified — 0 events on the probed date. The probe now **auto-walks back to the most recent PLAYED match** (last season's data is still served) and prints the actual per-player stat vector, so this can be closed today rather than in 27 days. |

### E0 addendum — the ESPN settlement contract, CONFIRMED

A later probe run (range walk-back → 2026-05-24, a real played match) closed
the last unknown. ESPN's **soccer** summaries carry per-player stats under
**`rosters[].roster[]`** as *self-describing* dicts (`name` / `abbreviation` /
`displayName`), **not** under `boxscore.players` with parallel arrays like
basketball and baseball — `boxscore.players` is empty for soccer. Stats are
therefore matched by NAME, with no column-index guessing at all.

The 14 confirmed fields, and their mapping:

| ESPN `name` / `abbr` / `displayName` | ours | use |
|---|---|---|
| `totalShots` / SHOT / Shots | `sh` | shots prop |
| `shotsOnTarget` / SOG / Shots On Goal | `sot` | **the flagship SOT prop** |
| `totalGoals` / G / Total Goals | `goals` | anytime goalscorer |
| `goalAssists` / A / Assists | `ast` | assists prop |
| `saves` / SV / Saves | `saves` | keeper saves prop |
| `shotsFaced` / SHF / Shots Faced | `shots_faced` | the save-rate denominator |
| `appearances` / APP | `app` | **the played flag** |
| `substituteAppearances` / SUB | `sub_app` | featured off the bench |
| `goalsConceded` / GA, `yellowCards` / YC, `redCards` / RC, `foulsCommitted` / FC, `foulsAgainst` / FA, `ownGoals` / OG | stamped | future card prop + data audit |

**Two findings that changed the build:**
1. **ESPN's soccer feed has NO minutes field.** So (a) the "did he feature?"
   flag rides on `appearances`, not minutes, and (b) the minutes-accountability
   loop (projected vs actual) must read **FPL's** per-gameweek `minutes` —
   already carried by the E1 source. An unused substitute reads as
   not-played, so settlement voids his props instead of scoring a fake zero.
2. **`shotsFaced` is unreliable** — the probed keeper shows `SV: 3` with
   `SHF: 0`. The save-rate read already requires ≥10 shots faced before it
   trusts a computed rate and otherwise falls back to the league-typical
   stopped share, so this degrades safely; treat SHF as a bonus, never a
   dependency.

**Consequences adopted into the plan:**
1. **The prop menu is modeled-but-unfrozen.** `labels.STATS` carries the researched five; the existing publish-time offered-market gate is what actually decides a publish — the same guard every sport already runs. Re-probe on match week and prune anything genuinely absent.
2. **Priors are unblocked.** FPL prior-season per-90s exist today, so E2's cold start is buildable now, not blocked on the season.
3. **The 3-way board is confirmed** — E2's normalizer extension proceeds as specified.
4. **Credit budget is a live constraint** (7,696 left). EPL prop pulls must inherit the same per-day game cap + delivery-window gating MLB/WNBA use; a third sport sharing one budget is an E3 config decision, not an afterthought.
5. **Settlement has a verified fallback regardless of ESPN**: FPL's per-GW rows carry minutes/goals/assists/saves, so an unparseable ESPN box degrades rather than blocking.

## The thesis in one paragraph

The engine's whole architecture was built so a new sport is a REUSE, not a
copy: `props_core` is sport-agnostic, the learning loops discover any sport
that follows the seams, and basketball's package is the explicit template.
EPL is the strongest possible third sport for this machine because its player
props (shots, shots on target, goalscorer, assists, keeper saves) are
**per-90-rate × expected-minutes × opponent-environment** stats — the exact
shape the WNBA model already prices — while its softest market (player props
on US books and pick'em apps, not the razor-sharp 1X2 mainlines) is exactly
where this system already lives. The unique soccer intelligence is real but
bounded: a 3-way (win/draw/loss) game-script read, squad-rotation risk as the
minutes model's core enemy, and goalkeeper/set-piece/penalty roles as
first-class factors.

## What the props are (verified)

Offered on US books via The Odds API (our existing paid source — EPL player
props confirmed available on the same event-odds endpoint MLB/WNBA use) and
on pick'em apps (Onyx confirmed; Chalkboard currently has NO soccer — verify
both in E0, and freeze the launch menu to what's actually postable):

| market_type (proposed) | prop | model shape |
|---|---|---|
| `epl_player_shots` | shots O/U | Poisson: per-90 shot rate × exp. minutes × opp shots-allowed env × game script |
| `epl_player_shots_on_target` | SOT O/U | same, SOT rate — the flagship (most structural, most offered) |
| `epl_player_goal_anytime` | anytime goalscorer YES/NO | P(goals ≥ 1) from xG-per-90 λ; penalty/set-piece role boosts; opp xGA + keeper factor |
| `epl_player_assists` | assists / goal contributions | xA-per-90 λ, share of team's expected goals |
| `epl_player_keeper_saves` | GK saves O/U | opponent SOT-for rate × own defensive env → expected SOT faced × save rate (the user's exact intuition, productized) |
| (E0-gated) `epl_player_tackles` / `epl_player_passes` | if books/apps actually post them | per-90 rate × minutes × opposition possession/style |

First/last goalscorer: excluded at launch (sequence props are high-variance
tail bets our honest-confidence framing sells badly). 3-way ML / draw-no-bet /
double chance / Asian handicap (video 1's menu): NOT products — they're the
sharpest markets in world sport — but the 3-way board is a first-class
**input** (game script, below).

## Data-source audit — existing sources first

| Existing source | EPL usefulness | Verdict |
|---|---|---|
| **the_odds_api** | `soccer_epl` sport key: 3-way h2h, totals, spreads/AH, + player props (goalscorer, SOT, shots, assists) on US books, same event-odds endpoint + credit budget | **REUSE — the consensus/steam/CLV spine works as-is**; E0 probes the exact prop market keys |
| **espn_api** | already sport/league-parameterized (the basketball work); ESPN serves soccer `eng.1` scoreboard/teams/rosters/boxscores with statuses in the same vocabulary our slate window + postponed handling read | **REUSE — the schedule/settlement spine**; E0 probes box-line fields (shots, SOT, goals, assists, saves per player) |
| **open_meteo** | stadium weather (wind/rain nudge totals slightly) | optional, low value — not at launch |
| mlb_stats_api / wnba_stats / pybaseball | none | n/a |
| rotowire | has predicted-XI soccer lineup pages — the rotation-risk gold — but it's the same JS-walled scrape that beat us on DvP | candidate only, risk-flagged; NOT load-bearing |

**New sources (E1):**

| New source | What it gives | Cost/risk |
|---|---|---|
| **Fantasy Premier League official API** (`fantasy.premierleague.com/api/`) | per-player: minutes by gameweek, goals/assists, **xG/xA/xGI**, position, injury/availability **status + news**, price/ownership; fixtures with difficulty ratings; full prior-season history for priors | **FREE, keyless, official — the anchor substrate.** Settlement backup + the availability/rotation signal |
| **football-data.org** (free tier, 10 req/min) | fixtures, results, standings — schedule redundancy | free; thin but reliable |
| **Understat** (xG shot-level, PPDA) | the richest xG env data | scrape-only, legally grey, breaks silently — same class we DECLINED for RotoWire DvP. Optional refinement source with the identical rule: degrade neutral, never load-bearing |
| FBref | deep stats | scrape-only — skip |
| Betfair exchange (video 2's midpoint idea) | true-price reference | UK-gated API; our multi-book consensus already plays this role. Future note only |

## The video ideas, honestly weighed

- **Video 1 (bet-type tour):** the 3-way/draw structure doesn't change our
  product (player props) but changes our *inputs*: the game-script factor
  must read a 3-way board (draw probability is signal — a likely-tight match
  suppresses shot volume late; a likely chase inflates the trailing side's).
  The existing odds normalizer's consensus board is 2-way (`prob_home` /
  `prob_away`) — **extending it to carry `prob_draw` + expected goal
  supremacy (from AH/spread) + total is a named engine task (E2), not an
  afterthought.**
- **Video 2 (value strategy):** his entire edge is "book price above the
  market's true midpoint = bet the value, trust the long run" — which is
  literally this engine's existing spine (multi-book consensus, market
  shrink, edge-vs-market gating, CLV grading). Nothing to add mechanically;
  two takeaways adopted: (1) his warning that EPL *mainlines* are the
  sharpest prices anywhere confirms our player-prop/pick'em focus is where
  softness lives; (2) his discipline framing (variance tolerance, no
  chasing) is already our honest-calibration product voice. His
  low-liquidity-league angle is out of scope (EPL only, per the ask).

## THE LAYER AUDIT — every intelligence/improvement layer, and how EPL satisfies it

This is the required audit: every layer MLB + WNBA have, with exactly how the
EPL build satisfies it. **"Inherited"** = works the moment the sport follows
the naming seams (zero or config-only code). **"Binding"** = a small
sport-specific adapter (the designed-for seam). **"Build"** = genuinely new.

| # | Layer | How EPL satisfies it |
|---|---|---|
| 1 | Niche plugin boundary (`Niche` ABC) | Binding: `EPLNiche` in a `niches/soccer/` package mirroring basketball's (league spec pins EPL; a La Liga later = same class, new spec) |
| 2 | Sport-tagged durable feed + stable angle_ids + `?sport=epl` route | Inherited: `sport` column + reader/server already parameterized; add `epl` to the route allowlist |
| 3 | Sport-parameterized ledger/players repos | Inherited: `ThesisRepo(table="epl_thesis_ledger")` — one migration, the WNBA pattern |
| 4 | Odds consensus + budgeted event-odds + delivery window | Inherited: `soccer_epl` sport key + `epl_*` config knobs; E0 probes prop keys |
| 5 | Preliminary→final staging, firm-aware (`stage final ⟺ priced`) | Inherited: shared firm predicate; soccer stager Binding (availability gate = confirmed XI instead of lineup card/injury report) |
| 6 | Hard firm-up cutoff (T−60 void sweep, store-driven) | Inherited: `epl_firm_cutoff_minutes = 60` — same contract the site already trusts. Note: XI drops ~T−75, so priced-and-confirmed angles exist before the cutoff, same rhythm as WNBA |
| 7 | Publish floor + per-game cap (no filler) | Inherited: `epl_publish_min_edge` / `epl_max_angles_per_game` (start stricter than WNBA: 0.04 / 20 — soccer counting stats are low-λ and noisy) |
| 8 | Calibration shifts (per-type + sided, holdout-gated) | Inherited: epoch-scoped `settled_sample` reads — wired in `_build_ctx` like WNBA |
| 9 | Market shrink + honest odds display + simple_call | Inherited: pure `props_core`; labels Binding (stat nouns: "shots on target", "saves") |
| 10 | Grades (prime/solid/pass) + proven-negative side blacklist | Inherited: `{sport}_side_track` from the epl ledger — the blacklist that made MLB honest will grow here from matchday 1 |
| 11 | Pick'em tiers + skip copy | Inherited: pure; directly serves the Onyx-style audience |
| 12 | bet_priority structural predictability | Binding: soccer structural priors (saves/SOT = structural; anytime-goal = tail event like HR; assists = noisiest) |
| 13 | Steam gate (market moved against us) | Inherited: `line_move` vs prior publish, `epl_steam_threshold` |
| 14 | CLV closing-line grading | Inherited: parameterized `grade_closing_lines` + epl market keys + credit cap |
| 15 | Receipts + projection_error + cleared_by + miss taxonomy | Inherited: sport-agnostic receipts; stat-noun map Binding |
| 16 | Minutes accountability (projected vs actual, learned correction) | Inherited module, Binding wiring: soccer minutes come from the box; **this is the loop that will catch rotation-model bias — soccer's #1 projection risk** |
| 17 | Model epoch layer (learning scoped to current model) | Inherited pattern: `niches/soccer/epoch.py` at epoch 1 + `epl_model_epoch` state |
| 18 | **Attribution loop** (factor scorecard, verdicts, dampeners, dial) | Inherited engine + Binding vocabulary: EPL's factor keys added to `EVIDENCE_FIELDS` + `FACTOR_SPECS` (like MLB's aliases) so every factor below is graded on its settled record from day one; `epl_attribution_feedback_enabled = False` until verdicts stabilize |
| 19 | **Data audit** (layer grading, wishlist, data-confidence dial) | Inherited engine + Binding `niches/soccer/data_ledger.py` (layers: `fpl`, `espn_box`, `consensus_line`, `odds_board_3way`, `xi_confirmed`, `xg_source`, `schedule_congestion`) — audited from the first settled angle |
| 20 | Weekly Discord autopsy (factors + worst misses + data section) | Inherited: `due_autopsy(sport="epl", epoch=1)` one call |
| 21 | LLM hypothesis notes | Inherited: add `"epl"` to the sports tuple — one line |
| 22 | Readiness probe (`attribution_status.py`) | Inherited: add epl + its epoch — a few lines |
| 23 | Slate window / day rollover | Inherited: shared `slate_window` with the soccer `state_of` classifier (EPL weekend-concentrated slates work under the same Central-date window) |
| 24 | Postponed/abandoned handling (terminal + void + reason/first-seen) | Inherited: ESPN soccer statuses map into the same classifier (postponements are a real EPL fact — winter fixtures, cup clashes) |
| 25 | n_confirmed / n_early / n_featured + postponed contract on the feed | Inherited: computed from the same durable rows — zero code |
| 26 | platform_stats cumulative totals | Inherited: auto-discovers `epl_thesis` the day it registers — zero code |
| 27 | Marketing pack + Discord channel | Inherited: `sport="epl"` + `DISCORD_WEBHOOK_EPL`; OFF until quality is proven (the WNBA lesson) |
| 28 | Validation/publish hard gate | Binding: soccer validation (prop offered, XI/availability sanity, game actionable) — thin module, MLB/WNBA pattern |
| 29 | Data probe script | Build: `scripts/probe_epl_data.py` (the WNBA probe pattern) — Railway-run before anything publishes |

Nothing on this table is skipped. 20 of 29 are inherited outright; 8 are the
designed-for bindings; 1 is genuinely new (the probe). That ratio is the
proof the SRA investment worked.

## The soccer-unique intelligence (what makes it EPL-shaped, not a re-skin)

1. **Minutes/rotation model — the heart.** Soccer's projection risk isn't
   matchup, it's *whether the player plays 90, 60, or 0*. Inputs: FPL
   status/news (official availability), recent-start pattern, **fixture
   congestion** (midweek European/cup games → rotation; the congestion factor
   reads the schedule the slate source already fetches), sub patterns
   (per-90 stars who get pulled at 70'). Output: expected minutes feeding
   every λ — graded forever by layer 16.
2. **Game script from the 3-way board.** Extend the odds normalizer to carry
   `prob_draw` + expected supremacy (AH) + total: a heavy favorite chasing
   nothing shoots differently than a trailing side; a high total lifts every
   shot/SOT/saves λ; a likely draw suppresses late volume. This is WNBA's
   margin/pace factor, translated to 1X2 language.
3. **Per-stat opponent environment** (the W3 lesson re-applied): SOT props
   price off opponent SOT *allowed*, saves off opponent SOT *generated*,
   goals off opponent xGA — never one blended "defense" number.
4. **Role factors:** penalty taker, set-piece taker (corners/frees inflate
   SOT + assists), position played tonight (a midfielder pushed forward is a
   different prop), keeper's save-rate quality for the saves prop.
5. **Priors before matchday 1** (the 30-day problem): epoch-1 launches with
   prior-season per-90 rates from FPL history (+ Understat if the optional
   source lands) shrunk toward position means — the WNBA `priors.py` pattern
   — so opening-weekend angles are honest early reads, firmed only when
   lines arrive, exactly like every other sport's cold start.

## Phases (~30 days; each phase green + pushed before the next)

- **E0 — Probes & menu freeze (days 1–3).** `probe_epl_data.py` against ESPN
  `eng.1` (scoreboard/rosters/box fields), The Odds API `soccer_epl`
  (exact prop market keys + book coverage + credit cost), FPL bootstrap.
  Output: the verified prop menu + field mappings; kill anything unoffered.
- **E1 — Data substrate (days 3–8).** `data_sources/fpl_api.py` (new,
  free/official), ESPN soccer bindings via the league-spec seam,
  football-data.org fallback, optional risk-flagged Understat source, soccer
  `data_ledger` vocabulary. All probe-verified.
- **E2 — Models + thesis (days 8–15).** The per-90 framework + minutes/
  rotation model + 3-way normalizer extension + factor stack + priors +
  `niches/soccer/thesis.py` (best-lean-per-player, publish floor, cap).
- **E3 — Niche end-to-end (days 15–20).** `EPLNiche`: slate/staging/firm
  cutoff/postponed/settlement (ESPN box, FPL next-day fallback), labels,
  structural profiles, migration (epl ledger + players), config block,
  `?sport=epl` route. Full-suite green with the sport dark.
- **E4 — Learning-stack registration (days 20–24).** Epoch file (1),
  attribution factor keys, data-ledger stamps, autopsy/hypothesis/probe/CLV
  registration, dials present and OFF. **Deliverable: the layer-audit table
  above re-verified line-by-line against code, in the doc.**
- **E5 — Dry run (days 24–kickoff).** Feed live-but-unlisted; Railway probes
  on real fixture data as lines post for opening weekend; firm-up rhythm
  verified against real XI timing; site prompt (EPL tab, account-gated
  first, same as WNBA's debut); marketing OFF.
- **E6 — Matchday 1+.** Publish conservatively (strict floor), let all three
  learning loops accrue; first weekly autopsy after opening weekend; dials
  stay OFF until verdicts stabilize; epoch-2 planning follows the evidence.

## Honest risks

- **Prop line coverage is the gating unknown** — if The Odds API's EPL prop
  depth on US books is thin (few players priced), firmed volume will be low
  at launch; the firm-or-void contract keeps that honest (few picks, not
  fake ones). E0 answers this with credits, not guesses.
- **Rotation is brutal** (a manager's whim zeroes a prop); the XI-confirm →
  firm window is ~75 min pre-kickoff — tight but identical in rhythm to
  WNBA's injury-report window, and the T−60 sweep already handles it.
- **Low-λ noise:** shots/goals are small-count stats; calibration caps and
  the strict publish floor start conservative on purpose.
- **No settled data for 30+ days:** every learning layer launches empty and
  fills from matchday 1 — the layers are the *machinery*, not a promise of
  day-one wisdom. The site's small-n honesty pattern (WNBA's) applies.

## What does NOT change

MLB and WNBA are untouched; `props_core` gains only additive factor/layer
vocabulary; the v1 feed contract stays byte-identical for existing sports —
`?sport=epl` is a new document, same shape.
