# Parlay Bay v2 (token model) + engine hardening — implementation spec

This is the source of truth for the build phase that follows the initial
engine-improvement + `output_feed` work. It supersedes the monetization section
of `docs/parlay_bay_and_engine_plan.md` (subscription-first → **token-first**)
and adds the engine-hardening workstreams that came out of auditing five days of
the system's own improvement suggestions.

Two golden rules carry over unchanged:

1. **The §0 boundary is absolute.** Parlay Bay never imports an onus4 internal
   module. It reads the `output_feed` contract (the `output_feed_v1` snapshot +
   the read route) and nothing else. The engine pushes; the site reads.
2. **Legal framing next to every angle:** *Parlay Bay presents data-driven
   suggestions and historical statistical analysis for entertainment. It does
   not give betting advice, does not guarantee outcomes, and does not place bets
   on anyone's behalf.* (Already baked into `output_feed/schema.DISCLAIMER`.)

---

## The two-repo workflow (why the split is a feature, not a hurdle)

An implementing agent works in one repo at a time. The boundary is exactly what
makes that fine: the repos talk through **one frozen interface**, so neither
session needs the other open.

- **Engine work** (Workstreams A–C + the read-route half of D) lands in an
  **onus4** session.
- **Site work** lands in a **parlay-bay** session built entirely against the
  **portable contract package** this spec produces:
  `output_feed/CONTRACT.md` + `output_feed/feed.example.json`. Copy those two
  files into the parlay-bay repo and the site has its complete marching orders —
  no engine access, not even a running engine (it develops against the example
  JSON as a mock, then points `FEED_BASE_URL` at the live read route at deploy).

Because the contract's **shape** is frozen, the accuracy fixes (Workstream C)
and the site (Workstream D-site) are independent — C changes the *numbers* in
the feed, never its shape.

---

## Monetization: token ("dabloons") model, per-game unlock

Replaces the subscription-first plan. Rationale: Stripe's per-charge fee
(`$0.30 + 2.9%`) makes direct sub-$2 "unlock this game" charges uneconomic, so
customers buy **dabloon bundles** and spend tokens with zero marginal fee.

**Unit of sale = one game's full angle set** (all its published angles +
reasoning + confidence/predictability tiers). That matches how a bettor
thinks ("what's the play for this game tonight"), and the feed already exposes
angles grouped by `game_pk`.

| Item | Dabloons | ~Price | Effective $/game |
|---|---|---|---|
| **Unlock one game** | 100 | — | — |
| Starter bundle | 500 | $5 | $1.00 |
| Slate bundle (a full day) | 1,500 | $12 | $0.80 |
| Week bundle | 5,000 | $35 | $0.70 |
| Whale bundle | 12,000 | $75 | $0.63 |

Optional "unlock whole slate today" SKU (~1,000 dabloons) to nudge the bundle.
Customer surface stays simple: a balance, "Unlock this game — 100 🪙", and 3–4
buy buttons. No per-angle pricing. The only two tunable levers are the unlock
price (100) and target $/game; bundle sizes fall out of the discount curve.

**Free tier:** today's games (teams, first pitch, starters, state), the live
scan-cadence indicator, plain-language "what we've gathered" bullets per game,
the per-game angle **count** (the tease), and the per-bet-type track record (the
trust hook). **Paid (token) tier:** the specific angles + full reasoning +
confidence/predictability tiers for the unlocked `game_pk`.

Reveal/billing key to the immutable identifiers the feed already exposes:
`game_pk` for the unlock unit, `angle_id` for individual angle provenance.

---

## Workstreams (engine — this repo)

Ordered so they land in one coordinated pass. Each is independently green
(tests) and its own commit, under SRA (one responsibility per module/commit).

### WS-A — Odds API full exploitation ($30 / 20,000-credit plan)
The free-tier throttle (3 games/day, 4 markets, 480-credit budget) becomes a
first-class signal on every angle.
- `config/global_config.py`: `the_odds_api_monthly_credit_budget → 19000`;
  `the_odds_api_event_odds_max_games_per_day → 20` (full slate);
  `the_odds_api_player_prop_markets` → the full modeled set
  (`batter_home_runs, batter_hits, batter_total_bases, batter_stolen_bases,
  batter_walks, batter_hits_runs_rbis, pitcher_strikeouts`).
- Timing: `MLBPropConsensus` fetches a game's props when it enters the delivery
  window and caches through it, capped refreshes — `~15 games × 7 markets ×
  ~3 refreshes ≈ 315 credits/day ≈ 9.5k/mo`, comfortably under 20k. No
  per-scan full-slate fetches.
- Payoff: `market_prob` on nearly every angle → real edge-vs-market + staking
  on every card, and `type_roi` stops being sparse.

### WS-B — Angle throughput observability
Kills the "zero predictions" class of false alarm and makes thin-enrichment
measurable.
- Publish per-scan angle metrics to `system_state` (`mlb_angle_metrics`):
  `angles_built`, `angles_suppressed` (by reason, from `mlb_angle_rejections`),
  `angles_thin`, `games_in_window`. Surface on the dashboard + in the feed's
  track-record block.
- An angle-mode niche emits an explicit "N angles built this cycle" signal
  rather than silence, so an empty/degraded cycle is visible.

### WS-C1 — Total-bases over-confidence + the monotonicity floor
Addresses the two real TB findings (predicted 44% vs actual 26%; nested
thresholds collapsing to 0.03).
- In `models/poisson.py` / `player_total_bases.py`: stop the `max(0.03, …)`
  floor from collapsing distinct tail probabilities (`P(≥5)=0.030` and
  `P(≥6)=0.008` must stay distinct); keep ≥3–4 sig figs and preserve
  monotonicity across a threshold family.
- Add an over-dispersion correction to the TB λ (the TB tail is fatter than
  Poisson — the model's own docstring notes it) so the +18% bias shrinks
  structurally, with `thesis_calibration` carrying the remainder.
- Make the calibration shift cap per-type (or raise it for structurally-biased
  types), since a proven +0.18 gap can't be closed by a ±0.10 clamp.

### WS-C2 — Gate "recommended"/"strong" on edge-vs-market
With WS-A giving real prices, a −EV lean (e.g. `player_hits/YES`) is never
featured as a strong/recommended play.
- The presentation tier a card exposes (`strength` / a recommendation field)
  becomes market-aware when a price is present: model-strong **and** +EV →
  strong; model-strong but market −EV → demoted to lean. Falls back to model
  conviction when no price exists.
- Revisit the `player_hits` baseline / `min_edge` in `thesis.py`.

### WS-C3 — Lineup-aware build + warm feeds (thin enrichment)
The most persistent real finding (395 angles, resurfaced 6×).
- Don't finalize/publish a `ready` build until lineups post **or** last-call;
  re-run on the lineup-post signal (the reprice loop already detects it — wire
  the trigger to angle rebuild).
- Warm the pybaseball/Statcast leaderboards at startup so they're hot by the
  delivery window. Thin angles stay *advisory* (never suppressed) but rare.

### WS-D-engine — Read route + frozen contract package
The only new coupling, and it's read-only.
- A small public read-only HTTP app: `GET /feed` → `output_feed_v1`;
  `GET /games/{game_pk}/angles` → that game's published angles. No write path.
- `output_feed/CONTRACT.md` (frozen v1 spec) + `output_feed/feed.example.json`
  (a full realistic sample) — the portable package the parlay-bay session
  consumes. The reveal unit is `game_pk`.

## Workstream D-site (the new parlay-bay repo — separate session)
- Next.js frontend + thin API; Postgres for users/tokens/transactions/unlocks;
  Stripe for dabloon **bundle** purchases (never per-unlock charges).
- Entitlement check = "does this user own an unlock for `game_pk`?" Free tier
  renders `feed.games`; paid reveal calls `/games/{pk}/angles`.
- Secrets (`FEED_BASE_URL`, `STRIPE_SECRET_KEY`, `DATABASE_URL`) live in the
  host env (Vercel), never committed. Build mock-first against
  `feed.example.json`, then flip `FEED_BASE_URL` to the live route at deploy.

---

## What we deliberately do NOT build
- The "zero MLB predictions to audit" throughput panic — a stale artifact of
  angle-mode (the auditor already excludes dormant prediction niches). WS-B
  makes the real state visible instead.
- "Budget exhausted on unquoted markets" — a Kalshi-pipeline-only path, not
  active in the default thesis-only mode. Its real kernel (enrichment
  completeness) is covered by WS-C3.

## Sequence
A → B → C1 → C2 → C3 → D-engine. A precedes C2 (real prices enable the −EV
gate). D-site starts against the frozen contract the moment D-engine lands.
