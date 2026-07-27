# EPL model v2 — turning the neutral placeholders into real reads

*Phase plan (M1–M6). Status: **M1, M2, M3 BUILT and green**; M4–M5 pending as
the season supplies data. Target was M1–M3 before matchday 1 (2026-08-21) —
met.*

| Phase | Status | What landed |
|---|---|---|
| M1 | **built** | `niches/soccer/team_env.py` — pure accumulator + table |
| M2 | **built** | `team_env_store.py` (I/O), ctx wiring, keeper workload + save rate |
| M3 | **built** | `niches/soccer/roles.py` — penalty / set-piece flags from FPL |
| M4 | pending | per-player shot history (needs the season to supply matches) |
| M5 | pending | new prop slots (after the first weekly autopsy) |
| M6 | **built** | suite green (1702), probe extended, doc status |

## The problem, stated honestly

The EPL engine's skeleton is complete and safe, but several factors it
already carries are **currently constants**. Today a Coventry keeper facing
Arsenal and a Manchester City keeper facing a promoted side are given the
**same 4.5 shots-on-target assumption**, and no attacker's projection knows
anything about the specific defence he faces.

| Factor | Today | After |
|---|---|---|
| `opponent_factor` | **always 1.0** (`ctx["opponent_env"]` is never populated) | per-stat, per-opponent |
| keeper `opp_sot_per90` | **flat 4.5 for everyone** | that opponent's real SOT volume |
| keeper `save_rate` | `None` → league-typical 0.70 | his own stopped share |
| `is_penalty_taker` | **always False** | the club's designated taker |
| `is_set_piece_taker` | always False | corner / free-kick duty |
| shots & SOT rates | positional baselines only (FPL has no shots) | real per-match counts as they accrue |

Nothing here is a bug — the guards all work, the model just has no opinion
yet. These phases give it one.

## Two research findings that shape the design

1. **FPL publishes set-piece roles directly.** `penalties_order`,
   `direct_freekicks_order` and `corners_and_indirect_freekicks_order` are
   real bootstrap fields (`None` when the player has no duty). So role
   detection is a **direct read, not an inference** — M3 becomes small and
   exact rather than a fragile heuristic.
2. **A keeper's save rate is derivable from FPL today.** A shot on target is
   either saved or scored, so `shots_on_target_faced ≈ saves + goals_conceded`
   — both are FPL fields. No new source, no scraping.

## Architectural rule for every phase

Each phase adds **one module with one job**, and they compose through the
seam that already exists: the thesis assembles a `PropInputs` bundle, and
`prop_specs` reads it. Concretely, in every phase below:

- the **math is pure** (a module that takes rows and returns a table),
- the **I/O is the niche's** (`_build_ctx` fetches and populates ctx),
- the **consumption is unchanged** (`thesis.py` already reads
  `ctx["opponent_env"]`, `p["opp_sot_per90"]`, `p["is_penalty_taker"]` — the
  fields exist and are wired; the phases only make them *real*).

That is why none of this touches the thesis, the niche's scan cycle, the feed
contract, staging, the firm-up guarantees, or any of the three learning
loops. **Every new factor is automatically graded by the attribution loop and
every new data layer by the data audit** the day it ships.

---

## M1 — `niches/soccer/team_env.py` (pure): the per-stat opponent table  ✅ BUILT

**One job:** turn played-match box lines into per-club, per-stat environment
factors. The WNBA lesson, applied: never one blended "defence" number.

Two lenses from one table, because soccer needs both directions:

- **allowed** — what this club concedes for a stat (an attacker facing them
  reads this): shots allowed, SOT allowed, goals allowed.
- **generated** — what this club produces (a KEEPER facing them reads this):
  their shots and SOT per match. This is what replaces the 4.5 constant.

Shape: `{club_key: {"allowed": {stat: factor}, "generated": {stat: per90}}}`,
each factor = club rate ÷ league rate, clamped (0.75–1.30) and shrunk toward
1.0 until the club has a real sample. Cold table → every factor 1.0, exactly
as today. Pure functions over box rows; no I/O.

**Cold start note:** on matchday 1 there are no played matches, so the table
is empty and the model behaves exactly as it does now — correct and honest,
not a regression. It warms from matchday 2 and is meaningful by ~matchday 5.
Optionally seed with last season's finishing table position as a *very* weak
prior; I lean against it (a promoted side's prior is misleading) and would
rather report "cold" via the data audit.

## M2 — wiring the table + the keeper's real workload  ✅ BUILT

**One job each, kept separate:**

- **`niches/soccer/team_env_store.py`** (new) folds every newly-finished match
  into the durable store and persists it under `epl_team_env`. Pure I/O, and
  free: the box is the same payload settlement already reads, and
  `record_match` is idempotent by match id so a match is fetched once ever.
  The scan's look-back widened from 2 days to 3 so a restart can't silently
  lose a matchday.
- **`niche._build_ctx`** reads that store and populates `ctx["opponent_env"]`.
  Refreshing the store deliberately happens OUTSIDE the ctx build — a day
  with no fixtures still has yesterday's finals to learn from.
- **`thesis.py`** delegates the attacker's factor to
  `team_env.allowed_factor` (one definition of the lookup and the clamp), and
  fills the keeper's `opp_sot_per90` from `generated_per_match` — an
  explicitly supplied value still wins, so the seam stays open.
- **`squad.py`** no longer hardcodes `_DEFAULT_OPP_SOT = 4.5` (how many shots
  a keeper faces is a fact about the OPPONENT, not about him), and computes
  each keeper's own `save_rate` as `saves ÷ (saves + goals_conceded)` from
  FPL, with the existing ≥10-shot floor before it's trusted. `goals_conceded`
  was added to the FPL normalizer.

Result: the saves prop finally prices off *this* opponent's shot volume ×
*this* keeper's stopped share — the model you originally described, complete.

**One bug found and fixed while testing M1:** a stat ESPN simply doesn't
report was being recorded as a genuine zero, which reads as "this club allows
nothing." The accumulator now tracks a PER-STAT match count and only records
a stat when both sides reported it, so a missing column stays a gap.

## M3 — `niches/soccer/roles.py` (pure): penalties and set pieces  ✅ BUILT

**One job:** read FPL's published set-piece orders into the role flags the
prop specs already consume.

- `penalties_order == 1` → `is_penalty_taker` (the λ bump already exists and
  currently never fires; a penalty is ~76% to be scored, so this is the
  single biggest lever on anytime-goalscorer).
- `direct_freekicks_order == 1` or `corners_..._order == 1` →
  `is_set_piece_taker` (the existing per-prop `set_piece_boost` then applies:
  assists +10%, shots +6%, SOT +4%).
- Order 2/3 → a smaller partial credit rather than a hard yes/no.

**Gate:** the E0 probe must first confirm these three fields are present in
the live payload (one probe line, no credits). If FPL ever drops them, the
module degrades to "no role known" and every flag stays False — today's
behaviour.

## M4 / M5 — superseded by a detailed plan

> **See `docs/epl_model_m4_m5_plan.md`.** Architecting these two in detail
> turned up two findings that reshape them, so the sketches below are kept
> only for history:
>
> 1. **Shots and SOT have no player-level rate at all today** — every forward
>    is modelled at the same 2.30 shots/90 positional baseline, because FPL
>    publishes no shot counts and `prior_totals` therefore has no `shots` key.
> 2. **FPL's bootstrap totals reset at the season rollover**, so what the code
>    calls `prior_minutes` becomes *current*-season minutes on matchday 1 —
>    which would open the season on positional baselines for every prop. The
>    real prior season lives in `element-summary.history_past`. Fixing this
>    (M4a) is the highest-value item left and must ship BEFORE matchday 1.
>
> The M5 table below also lists ideas whose box data we don't currently parse;
> the new plan ranks candidates against `espn_data._ALIASES` instead.

## M4 — real shot volume (the honest weakness closed) — *superseded*

**One job:** accumulate per-player, per-match `shots` / `shots_on_target`
from the ESPN boxes the settlement already fetches, into a small rolling
store, and expose them as `current_totals` / `current_minutes` — fields
`PropInputs.rate()` **already blends**. FPL gives xG (chance *quality*), not
shot *volume*, so until this lands a striker who takes six speculative shots
reads like one who takes two good ones. Real by roughly gameweek 8; the
existing `blended_rate` handles the transition with no new logic.

## M5 — new prop slots (registry entries only) — *superseded*

With M1's **style** table available, each of these is one `PropSpec` plus its
label/settlement vocabulary — no other change anywhere:

| Idea | λ shape | Needs |
|---|---|---|
| Keeper claims / punches | opponent crosses per match × claim rate | crosses in the box data |
| Defender clearances | opponent long-balls × his share | style table (M1) |
| Midfielder tackles | opponent possession share × his rate | style table (M1) |
| Player to be carded | referee card rate × his foul rate | referee assignments |

Each ships only if the market is actually offered (the publish-time
offered-market gate decides) and only once its data source is verified by
probe. If a new idea needs a genuinely new INPUT, it is added to
`PropInputs` **once** and every future spec can read it.

## M6 — verification, suite, push

Full suite green; the probe extended to report the new FPL fields and the
team-env table's warmth; the data audit's layer vocabulary extended
(`opponent_env`, `roles`, `shot_history`) so the engine grades whether each
new input actually earns its keep.

---

## Order and reasoning

1. **M3 first** — smallest, most exact, biggest single lever (penalties), and
   it works on matchday 1 because FPL publishes it now.
2. **M2 + M1** — the opponent table and the keeper's real workload; the
   biggest structural gap, though it only becomes meaningful from matchday 2.
3. **M4** — needs the season to supply data; ship the plumbing early so it
   accumulates from matchday 1.
4. **M5** — after the first weekly autopsy tells us which of the five
   existing props is actually working.

## What does NOT change

The thesis, the niche's scan cycle, staging, the firm-up cutoff, the feed
contract, the site, and all three learning loops. Every phase fills an input
that is already wired — which is exactly what the `PropInputs` seam was built
for.
