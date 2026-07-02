# onus4 → Parlay Bay: Engine Improvements + Monetization Plan

**Purpose.** This is the implementation brief for the next build phase: harden the
onus4 analytics engine and stand up **Parlay Bay**, a separate consumer product
that sells access to onus4's MLB angles. It is written to be handed to an
implementing agent (Fable 5). It is grounded in the *current* code — every
section says what already exists, what the real gap is, and how to close it under
Single-Responsibility Architecture (SRA).

**Read this first — the anti-duplication rule.** Several requested "new modules"
already exist (`validation.py`, `matchup_history.py` + `store/repos/mlb_matchup.py`,
`player_stolen_bases.py`, `candidate_ranker.py`, the additive `mlb_thesis` memory,
the `mlb_live_board` publication). **Do not rebuild these.** Extend or formalize
them. Each section below flags "ALREADY EXISTS" vs "GENUINELY NEW" explicitly.

**Legal framing (bake in from day one, everywhere angles show — footer, signup,
next to each angle):** *Parlay Bay presents data-driven suggestions and historical
statistical analysis for entertainment. It does not give betting advice, does not
guarantee outcomes, and does not place bets on anyone's behalf.*

---

## 0. The one hard architectural boundary

```
onus4/            analytics engine (this repo) — owns all modeling + validation
  └── output_feed/   NEW: the ONLY thing Parlay Bay may read. A stable, versioned
                     published contract of angles + track record.

parlay-bay/       NEW separate repo — frontend, billing, auth, user DB.
                  Reads output_feed ONLY. Never imports an onus4 internal module.
```

**Rule Fable must enforce:** Parlay Bay never imports from or calls onus4 internals.
It reads the `output_feed` contract (a DB table / JSON feed / small read API). This
keeps the engine free to change internals without breaking the site, and guarantees
a website bug can never touch the analysis engine. This is the single most important
line in the whole plan.

---

## 1. Auditor as a niche-enforcement **hard gate**

**Status: LARGELY EXISTS — needs promotion from "soft stamp" to "hard gate" + one
new check.**

What exists today:
- `niches/mlb/validation.py::build_validation_patch` already computes:
  `no_matched_game`, `unresolved_player_id`, `scratched:*`, `lineup_not_confirmed`,
  `pitcher_not_listed_starter` (role validity — a K prop must be the *starter*),
  `game_not_actionable:*`, `thin_enrichment:*`. It sets `validation_ok = (no flags)`.
- `niches/mlb/thesis.py` already **drops scratched players** during build (the
  `enrich_fn` returns `None` for a scratched subject → no angle).
- `audit/` + `niches/mlb/audit_checks.py` re-check angles post-hoc (calibration,
  ROI, thin-data, unresolved player), and `settlement_audit.py` verifies after the
  game that the prop's subject actually appeared in the box score.
- `roster_context.py`, `availability.py`, `lineup.py::is_scratched` supply the
  roster/lineup truth.

**The real gaps (this is the work):**
1. **Promote validation to a hard pre-publish gate.** Today most flags are advisory
   (shown, not enforced). For a *public* product, an angle that fails a
   correctness check must never reach `output_feed`. Add a single gate function
   (e.g. `validation.py::angle_publishable(patch) -> (bool, reason)`) that treats a
   defined set of flags as **disqualifying** (`no_matched_game`,
   `unresolved_player_id`, `scratched:*`, `pitcher_not_listed_starter`, and
   `game_not_actionable:final`) vs **advisory** (`thin_enrichment`,
   `lineup_not_confirmed` — these downgrade confidence, not drop). Wire it at the
   single choke point where angles are assembled for publication (the niche's board
   publish path, `niche.py` ~line 240–266), not inside each model.
2. **New check — "prop type is actually offered."** Confirm the angle's `market_type`
   maps to a prop the tracked books actually list before publishing. Cheapest
   correct source: the Odds API markets the system already requests
   (`config.the_odds_api_player_prop_markets`) + the discovered-market set. Add
   `validation.py::prop_type_offered(market_type, offered_set) -> bool`. This kills
   the class of "angle for a bet nobody can place."
3. **Log every rejection with its reason** to a durable store (reuse the
   `mlb_thesis`/suggestions tables or a small `angle_rejections` table) so the
   public track record can honestly say "N angles suppressed for data-integrity"
   and so Fable/you can debug.

**SRA:** validation stays a pure function producing a verdict; the *gate* is one
call at the publish choke point; the auditor package keeps doing post-hoc review.
No integrity logic leaks into the Poisson models. **Value: HIGH** — this is the
credibility firewall for a product that sells picks to strangers.

---

## 2. `bet_priority/` — rank bet **types** by structural predictability

**Status: GENUINELY NEW.** Note: this is **not** `candidate_ranker.py`.
`candidate_ranker.py` ranks *individual priced props* by edge/conviction/confidence
for a given slate. `bet_priority` ranks *bet TYPES* by how intrinsically learnable
they are. Different responsibility, different module. Keep both.

**2a. Document why strikeouts win (do this first, it's the template).**
Grounded reasons, consistent with the calibration data (pitcher-K has been
underconfident → a systematic winner; total bases overconfident → the loss leak):
- **Single-actor skill:** a pitcher's K count depends mostly on *his* skill + the
  opponent lineup's aggregate K-rate — not on 9 teammates' sequencing (unlike total
  bases, where a hitter needs *others* to be on base / the game to unfold).
- **Clean, dense data:** K/9 and opponent team K% are well-covered and stable.
- **Large per-game sample:** a starter faces ~20–27 batters, so the Poisson mean is
  high and the tail is well-behaved — less variance than a hitter's ~4 PA.
Write this as `bet_priority/README.md` (or a docstring); it defines the scoring axes.

**2b. Build `bet_priority/` scoring module** (pure, deterministic, no I/O). Score
each candidate bet type on:
- **Single-player dependency** (fewer external actors = higher score),
- **Data quality/availability** (is the driving stat well-covered in our sources?),
- **Per-game opportunity sample** (starter batters-faced ≫ bench AB),
- **Realized hit-rate feedback** — pulled from the existing `mlb_thesis` per-type
  ROI/calibration once a type has a track record (`repo.type_roi`,
  `repo.type_calibration`). This closes the loop: early scores are structural
  priors, later scores are empirical.

**2c. Use the scores two ways:** (1) prioritize which types the engine surfaces /
builds next; (2) pass a per-type "predictability tier" onto each angle so Parlay
Bay can visually downweight low-predictability types (e.g. total bases) rather than
present them as equals.

**SRA:** `bet_priority` consumes numbers others computed (like `candidate_ranker`
does), produces a ranking, touches no data source and no model. **Value: MED-HIGH**
— strategic; cheap to build; directly improves what the product leads with.

---

## 3. Walks: `matchup_engine` (pitcher × batter) + a walks sub-model

**Status: INFRASTRUCTURE EXISTS, DATA + MODEL ARE NEW.**

What exists: `matchup_history.py` + `store/repos/mlb_matchup.py` already implement
exactly the pattern Section 3 asks for — normalized pitcher×batter pair keys, a
durable accumulating pair record, and a **shrinkage blend** (`games/(games+k)`) so a
pair barely moves the model until it's been seen many times, then moves it
meaningfully. **This is the confidence-downweight the note asks for, already built.**
Reuse it; do not write a second one.

The real gaps:
1. **There is no walks market/model yet.** Add `player_walks` (batter walks) and,
   if the books list it, `pitcher_walks`, following the well-worn add-a-prop-type
   path (see §7 "how to add a prop type"). The batter-walks sub-model weights BB%
   + plate discipline; pitcher-walks weights BB/9 + opposing-lineup discipline —
   both signals largely already fetched (Stats API `baseOnBalls`, FIP component).
2. **PA-level pair walk history (the specialization).** Today `mlb_matchup` records
   *settled prop outcomes* (did the YES hit) — good for a shrunk prior, but walks
   benefit from **plate-appearance-level** history (how often THIS pitcher walks
   THIS batter, career). Build a thin accessor in `pybaseball_source.py` (Statcast
   game logs / `statcast_batter` vs pitcher) that returns career PA + walk count for
   a pair, and feed it into the walks sub-model as a second, stronger-when-dense
   signal alongside the existing outcome-level blend.
3. **"Pitches around him" flag.** Distinguish *broad plate discipline* (batter walks
   vs everyone) from *this pitcher avoids this batter* (pair walk-rate ≫ batter's
   general BB%). When the pair rate materially exceeds the batter's baseline AND
   sample is adequate, stamp a flag + reasoning text ("Starter has walked X in N of
   M career PA — pitches around him"). This is the differentiated, sellable insight.

**SRA:** `matchup_engine/` (or keep it inside the existing `matchup_history` +
`mlb_matchup` pair, extended) owns *only* pair identity + the walk-specific read and
the intentional-walk heuristic; the walks *model* owns the Poisson/rate math; the
shrinkage formula stays shared. **Value: MED** (novel insight, but walks are a
thinner market — verify the books list it before over-investing).

---

## 4. Persistent, additive, per-bet-type memory

**Status: LARGELY EXISTS.** The `mlb_thesis` repo (`store/repos/mlb_thesis.py`) +
additive PRAGMA-guarded migrations already give you: every angle durably recorded
(`record()`), per-type ROI (`type_roi`), per-type calibration (`type_calibration`),
per-type win-rates. Migrations are additive by construction — adding a new bet type
or column never wipes existing history. This already satisfies "grows off itself,
old types keep accumulating while new ones develop, never reset."

The real gap is **exposure, not storage**: a clean, stable **per-bet-type track
record read** for the public product (hit-rate + ROI + calibration since inception,
per type), surfaced through `output_feed` (§0), not by Parlay Bay reaching into the
repo. Add `output_feed`-side reader that snapshots `type_roi`/`type_calibration`
into the published contract. **Value: MED** (mostly wiring); it's the *trust
mechanism* for the paid product, so it's not optional — just cheap.

---

## 5. Stolen bases: add speed + catcher signal to the existing model

**Status: MODEL EXISTS, ENRICHMENT IS NEW.** `player_stolen_bases.py` already
prices SB as a Poisson over season SB/G and is gated to real base-stealers
(`_MIN_SB_PER_GAME`). It currently uses **only** season SB/G — no sprint speed, no
catcher.

The real gaps (all additive to the existing model, matching the K "easy type"
pattern):
1. **Sprint speed** — new `pybaseball_source.py` accessor for Baseball Savant
   `statcast_sprint_speed` (ft/s), shared-leaderboard-cached exactly like the
   existing `_savant_board` expected-stats calls. (Confirmed: no sprint-speed code
   exists yet.)
2. **Opposing catcher caught-stealing rate** — from Stats API (catcher CS%); a fast
   runner vs a weak arm is a much stronger signal than raw speed.
3. **Attempt rate + success rate** — already partly in the season line (SB, plus
   `caughtStealing`/`stolenBasePercentage` seen in the raw dump); extract and fold
   in.
Combine as a multiplicative refinement on the SB/G base rate, same shape the other
models use for matchup factors, so confidence rises only when the layers are present.

**SRA:** the source adds a dumb accessor; the model adds one enrichment factor; the
catcher lookup is a small helper. **Value: HIGH-for-effort** — SB is structurally an
"easy type" like K (single-player skill, stable, measurable), the model already
exists, and the enrichment is small and high-leverage.

---

## 6. `output_feed/` — the publication contract (enables everything downstream)

**Status: DE-FACTO EXISTS AS A BLOB — needs formalizing.** The niche already
publishes a fully-assembled board to the `mlb_live_board` system_state key each scan
(`niche.py:266`), and the dashboard reads that snapshot read-only. That's the seed of
`output_feed`, but it's (a) latest-only (no durable history/IDs for reveal state +
track record) and (b) an internal blob, not a versioned public contract.

Build `output_feed/` to own exactly:
1. **A stable, versioned schema** for a published angle (id, game, player, team,
   bet type, side, line, confidence tier, predictability tier from §2, reasoning
   bullets, `validation`-gated=true, published_at) + a per-type track-record block
   (from §4). Version it so Parlay Bay can pin.
2. **Durable append** — every *published* (gate-passed) angle persists with a stable
   `angle_id` (the `mlb_thesis` row already exists per angle — reference it) so
   Parlay Bay can key reveal-state/billing to an immutable id and show honest
   history.
3. **One read surface** — a table or a tiny read-only JSON/HTTP endpoint that
   Parlay Bay consumes. No write path from the site; the engine pushes.

**SRA:** `output_feed` is the *only* seam; it reads engine stores and exposes a
frozen contract, holds no modeling logic. **Value: CRITICAL** — nothing in Parlay
Bay ships without it.

---

## 7. Reference: how to add a prop type (walks, batter-K) — the existing pattern

Adding a prop type is a well-worn 4-touch change (there are already 6). Fable should
follow this exactly rather than inventing a path:
1. `niches/mlb/labels.py` — one entry in `_BET_TYPE_LABELS` + add to
   `PLAYER_PROP_TYPES` (and `PITCHER_PROP_TYPES` if it names the pitcher).
2. `niches/mlb/models/<new>.py` — a `QuantModel` subclass (copy the closest
   existing model; keep it single-signal-first).
3. `niches/mlb/niche.py` — register in `self.models` + `_TYPE_TO_MODEL`.
4. `config/global_config.py` — add the Odds API market string to
   `the_odds_api_player_prop_markets` **only after confirming the book lists it**
   (batter_walks / pitcher_walks / batter_strikeouts availability is an open
   question — verify first; the probe `scripts/probe_mlb_data.py` already lists the
   unused-but-available Odds markets).
Calibration, matchup blend, validation, memory, and the dashboard badge all pick it
up automatically once these four touches are done — that's the payoff of the
existing SRA.

---

## 8. Parlay Bay (separate repo) — product build

Reads `output_feed` only. Suggested stack: Next.js frontend, thin API layer, Stripe
billing + token ledger, auth, users/tokens/transactions/reveal-state DB.

**Free (no token/subscription):** today's games list (teams, first pitch, starters),
live scan-cadence indicator ("last scanned 4m ago / next in 12m" — the engine already
tracks scan pulse; expose it via `output_feed`), plain-language "what we've gathered"
bullets per game, and **per-bet-type track record** (the trust hook, from §4).

**Paid (token reveal or subscription):** the specific angle + full reasoning
breakdown + confidence/predictability tier.

**UX must-haves** (mirrors the existing dashboard's strengths, consumer-polished):
plain-English bullets not stat dumps; explicit "prop bets this supports" per game;
confidence tiering reused as a visible tier; predictability tier from §2 visually
downweighting low types; the legal disclaimer adjacent to every angle.

**Monetization sequencing (recommend):** ship subscription first (simplest to reason
about, predictable revenue, one entitlement check) with the token-reveal model as a
fast-follow (needs the per-angle `angle_id` from §6 to bind reveals to immutable
angles). Both depend on §6 existing first.

---

## 9. Build order (dependencies)

1. **§6 `output_feed`** — unblocks Parlay Bay entirely. Do first.
2. **§1 hard gate + prop-offered check** — nothing should reach `output_feed`
   unvalidated; build alongside §6.
3. **§4 track-record read** — small, needed for the free tier's trust hook.
4. **§5 stolen-base enrichment** — high value, low effort, self-contained.
5. **§2 `bet_priority`** — cheap, improves what the product leads with.
6. **§3 walks** — after confirming the book lists walk props; largest data lift.
7. **§8 Parlay Bay** — can start against §6's contract as soon as it's frozen; the
   engine sections above can land in parallel and just enrich the feed.

---

## 10. Guidance for the implementing agent (Fable 5)

- **Extend, don't duplicate.** Honor every "ALREADY EXISTS" above. If you believe a
  rewrite beats an extension, say so explicitly and why before doing it.
- **You are empowered to improve beyond this plan** where it's reasonable and stays
  within SRA — but for each such improvement, state plainly *what* you changed and
  *why*, and keep it to one responsibility per module/commit.
- **Per-part commits on a branch; the human merges.** Keep each part independently
  green (tests). Follow the repo's existing test conventions (migration-count tests,
  per-type calibration tests, etc.).
- **The boundary in §0 is non-negotiable.** No Parlay Bay → onus4-internal imports.
- **Verify book availability before building a market** (walks especially).
