# EPL model v2, phases M4 + M5 — real player rates, and new prop slots

*Status: PROPOSED — nothing built. Follows M1–M3 (built, green). Written
against the code as it stands after commit `e88623d`.*

M1–M3 fixed the **match environment**: who the opponent is, how busy the
keeper will be, who takes the penalties. M4 fixes the **player**, and M5 turns
the resulting substrate into new sellable props.

---

## Two findings that reshape this plan

I checked these in the code rather than assuming them. Both change what M4
should be and when it should ship.

### Finding 1 — every forward in the league has the same shots rate

`PropInputs.rate("shots")` resolves to `blended_rate("shots", position, …)`.
Trace the inputs `squad.py` actually supplies:

- `current_totals = {}` → nothing
- `prior_totals = {"goal": xg, "assists": xa, "saves": saves}` — **no
  `shots`, no `shots_on_target`**, because FPL doesn't publish them

So `per90()` gets `total=None`, returns `None`, and `shrunk_rate` falls
through to the positional baseline. The consequence, stated plainly:

> **Today, Erling Haaland and a fringe substitute forward are both modelled at
> exactly 2.30 shots per 90** — the `FWD` baseline in `priors.py`. Two of our
> five props (shots, shots on target) currently have *no player-level
> differentiation at all*. Only minutes, the opponent factor and the game
> script separate two forwards on the same team.

Goals, assists and saves are fine — those have real per-90s from FPL's
xG/xA/saves. It is specifically the two shot props that are running on four
numbers.

### Finding 2 — the priors cliff at the season rollover

`docs/epl_plan.md` records the E0 probe reading Haaland at "xG 25.50 / 2953
min" and calls it *last season's* priors — correct, because the probe ran in
preseason. But `squad.py` reads those from **bootstrap**, and FPL's bootstrap
`elements[]` totals **reset to zero when the new season starts**. The field
is named `prior_minutes` in our code; its source is "whatever season bootstrap
is currently counting."

So on matchday 1, `prior_minutes ≈ 0`, `per90()` refuses a sample under 45
minutes, and **every player in the league prices off the positional baseline
alone** — goals and assists included. The model is at its blindest in exactly
the weeks the current-season sample is thinnest.

The real prior-season data isn't missing. The E0 probe already confirmed
`history_past` **carries 4 seasons** — it's in `element-summary`, one request
per player, which is why E1 didn't reach for it.

**This is the single highest-value item remaining, and it is not a "wait for
the season" item — it needs to ship before matchday 1.** It becomes M4a.

---

## M4a — the prior-season store (ships BEFORE matchday 1)

**One job:** give every player a real last-season per-90 that survives the
bootstrap reset.

| Module | Kind | Responsibility |
|---|---|---|
| `niches/soccer/player_history.py` | **pure** | fold one `element-summary` payload into a store entry; build `{player_id: {prior_totals, prior_minutes, current_totals, current_minutes}}` |
| `niches/soccer/player_history_store.py` | **I/O** | keep the store warm — fetch a bounded slice of players per scan, persist under `epl_player_history` |

**The cost problem and its answer.** `element-summary` is one request per
player and there are ~560 of them. Two properties make this cheap:

1. `history_past` changes **once a year**. It gets a very long cache TTL
   (7 days) in `fpl_api.cache_ttl_for` — a new query kind, not a change to
   the existing ones.
2. The store fills **incrementally**: N players per scan (start at 25), newest
   first by expected relevance, persisted as it goes. It warms fully within a
   few hours of a cold start and costs ~25 cheap requests per scan thereafter,
   most of them cache hits.

This is the same accumulate-and-persist shape M1's team-env store already
uses, deliberately — one pattern, learned once.

**What it yields per player:**

- `history_past` (last completed season) → `prior_totals` + `prior_minutes`
  — **true** priors, immune to the rollover
- `history` (this season, per gameweek) → `current_totals` + `current_minutes`
  for goals / assists / saves, plus real per-match minutes

`squad.py` then reads its `prior_*` fields from the store and falls back to
bootstrap when the store is cold — so a cold store is exactly today's
behaviour, never worse.

---

## M4b — the shot-volume harvest  ✅ GATE PASSED

**Probe verdict (2026-07-27), on the played match 2026-05-24:**

```
players: 40 · SHOT field present on 40 · non-zero on 15
match total: 29 shots · 12 on target
  Valentín Castellanos: 4 · Brenden Aaronson: 4 · Tomás Soucek: 3 …
✓ VERDICT: real per-player shot data. M4b is buildable.
note: Mads Hermansen has SV=3 but SHF=0.0 — shotsFaced is unreliable
```

29 shots / 12 on target is a normal Premier League match, so ESPN's
per-player shot columns carry real data and the harvest below can be built.
Two side findings: `shotsFaced` **is** stubbed (a keeper with 3 saves faced 0
shots), which retro-justifies M2 deriving keeper workload from the opponent's
*generated* SOT instead; and the accented and mononym names in that list
(`Valentín`, `Tomás`, `Pablo`) are exactly the identity cases I1 now folds.


**One job:** accumulate per-player `shots` / `shots_on_target` from the ESPN
boxes, because FPL never publishes them and Finding 1 is otherwise permanent.

xG measures chance *quality*, not shot *volume*. A striker who takes six
speculative shots and one who takes two good ones can have identical xG. Only
the box tells them apart.

### The one-fetch rule

M1's `team_env_store` already fetches every finished match's box exactly once.
M4b needs **the same boxes**. Fetching them twice would double the request
cost and duplicate the "which matches have I seen" bookkeeping.

So M4b **refactors `team_env_store.py` into `niches/soccer/match_harvest.py`**:
one pass that fetches each unseen final's box once and hands it to every
registered recorder.

```
match_harvest.py          — I/O: which matches are new, fetch once, persist all
  ├── team_env.record_match       (pure, M1 — unchanged)
  └── shot_history.record_match   (pure, M4b — new)
```

Each recorder keeps its **own** `seen` list, so adding a recorder later is
safe and the harvest fetches a box if *any* recorder still needs it.

### The denominator trap (the part that makes this correct)

Shots come from ESPN. Minutes come from FPL. If the harvest starts in
gameweek 8, a player's shot total covers 8 matches while his FPL minutes cover
16 — and `shots ÷ minutes` reads **half his true rate**. That is a silent,
systematic bias toward the under, and it is the obvious way to get this wrong.

**Rule: the numerator and the denominator must be scoped to the same
matches.** `shot_history` therefore stores, per player, both the totals *and*
`matches` — the count of observed matches he actually played in — and exposes

```python
def shot_rates(entry, avg_minutes_per_app) -> tuple[dict, float]:
    """(current_totals, current_minutes) over the matches WE OBSERVED."""
```

so `current_minutes = matches × avg_minutes_per_app`. `blended_rate` then
divides like against like. `avg_minutes_per_app` already exists in the squad
entry.

### The name-join gate

The shot store is keyed off ESPN box lines; the squad is keyed off FPL. The
two are joined **by normalized name**, which is what `_settle_game` already
relies on — but soccer names are the hard case ("Gabriel Martinelli" vs
"Gabriel Teodoro Martinelli Silva").

M4b therefore ships with a **measured join rate**, not an assumed one:

- the probe prints matched / unmatched counts against a real squad,
- `shot_history` is exposed as its own data-audit layer, so the engine grades
  from settled outcomes whether it earned its keep,
- unmatched players simply keep today's positional baseline — a miss degrades
  to the status quo, never to a wrong number.

If the join rate comes back poor, the fix is a small alias table in one place,
exactly like `espn_data._ALIASES`.

---

## M4c — wiring, and the backfill

- **`squad.py`** reads `prior_*` from the M4a store and `current_*` from M4a +
  M4b, keeping every existing fallback. No new logic in the thesis: it already
  passes `current_totals` / `current_minutes` straight into `PropInputs`, and
  `blended_rate` already handles the transition. **This is the phase where the
  work done in E2 pays off — there is no new blending code to write.**
- **`data_ledger.py`** gains two layers: `prior_season_history` and
  `shot_history`, so both are graded by the data audit the day they ship.
- **`scripts/backfill_soccer_history.py`** (new): walks the season's played
  dates once and folds every box into the stores. Without it, a store that
  ships in October starts cold and is useless until December. With it, M4b is
  meaningful the day it lands. This is a one-shot operator script, not part of
  the scan.

---

## M5 — new prop slots

**One job per prop: append a `PropSpec`.** The registry seam built in E2 means
a new prop is a spec + its vocabulary, with no change to the thesis, the
niche, staging, the feed, the site, or any learning loop.

### The recipe (this is the whole "make it modular" ask, concretely)

1. `prop_specs.py` — append a `PropSpec(stat=…, lam_fn=…, positions=…)`
2. `labels.py` — add the stat to `STATS`, `_ODDS_KEY`, `_STAT_NOUN`,
   `_TYPE_LABEL`, `_BOX_KEY`
3. `priors.py` — add a positional baseline row
4. `espn_data.py` — add the box alias **only if the stat isn't already parsed**
5. `priors.structural_profiles` — declare how structural the prop is

Steps 1–3 are always required; 4 is often already done; 5 is one line.

**If a new input is genuinely needed, it goes into `PropInputs` once** and
every future spec can read it — that is why the dataclass already carries an
unused `team_context` dict.

### Why shipping a speculative prop is nearly free

A prop no book prices never gets a consensus line, so it never firms, so the
firm-up cutoff voids it before kickoff (`test_the_firm_up_cutoff_voids_
unpriced_early_reads` pins exactly this). **A prop the market doesn't offer
costs an early read that quietly disappears — it can't reach a buyer
mis-priced.** That is what makes M5 a low-risk place to experiment.

### Candidates, ranked by what we can actually build

I checked each against `espn_data._ALIASES` — the box vocabulary we already
parse. This corrects the M5 table in `epl_model_v2_plan.md`, which listed
several ideas whose data we don't currently read.

| Prop | Box data | λ shape | Still needs |
|---|---|---|---|
| **Player to be carded** | ✅ `yellow`, `red`, `fouls` already parsed | his fouls/90 × referee card rate × game-script (a derby/underdog sees more) | referee assignment for the strong version; a fouls-only version works now |
| **Player tackles** | ✅ `tackles` already parsed | tackles/90 × minutes × opponent possession share | possession in the team-env table (a stat row, not new code) |
| **Player passes** | ✅ `passes` already parsed | passes/90 × minutes × possession | same |
| **Keeper claims / punches** | ❌ not parsed | opponent crosses × claim rate | new aliases + probe confirmation |
| **Defender clearances** | ❌ not parsed | opponent long balls × his share | new aliases + probe confirmation |

**Recommendation: cards first.** It is the only candidate that is (a) fully
supported by data we already parse and settle, (b) a genuinely popular market
books do offer, and (c) structurally decent — one actor, a binary outcome,
and a referee effect that is real and knowable. Tackles second, once
possession is in the team-env table (M1 made adding a stat row trivial — it's
one entry in `STATS`).

**"The goalie thing" and ideas like it.** The pattern you described — a
keeper's workload derived from what the opponent generates — is now the
`generated` lens of the M1 table, and it generalises: any prop of the form
*"player rate × opponent's generated volume"* is a spec plus a stat row. That
is the upgrade path for the research you wanted to do.

### Gate

Every candidate ships only when the **match-week menu freeze** confirms the
market is offered (`probe_epl_data.py --odds`, ~Aug 19–21) *and* its data
source is probe-verified. Nothing here is built on a market we haven't seen.

---

## Order, and why

1. **M4a — prior-season store.** Before matchday 1. It is the difference
   between opening on real per-90s and opening on four positional constants.
2. **M4b + M4c — shot harvest, one-fetch refactor, backfill.** Plumbing ships
   early so it accumulates from matchday 1; it becomes meaningful ~gameweek 8.
3. **M5 cards.** After the first weekly autopsy tells us which of the five
   existing props is actually working, and after the menu freeze.
4. **M5 tackles/passes** — only if the autopsy says the shot props are
   carrying, i.e. don't add breadth before depth is proven.

## What does NOT change

The thesis' shape, the niche's scan cycle, staging, the firm-up cutoff, the
feed contract, the site, and all three learning loops. Every phase either
fills an input that is already wired or appends one registry entry. The
attribution loop grades each new factor and the data audit grades each new
layer automatically, the day it ships.

## Honest risks

| Risk | Mitigation |
|---|---|
| ESPN↔FPL name join is poor | measured, not assumed (M4b); unmatched → today's behaviour; alias table in one place |
| `element-summary` at ~560 players is slow | 7-day TTL (it changes yearly), 25/scan incremental warm, persisted |
| Shot store started mid-season biases rates low | same-match numerator/denominator rule + the backfill script |
| A new M5 prop is never offered | it never firms and is voided at the cutoff — costs one invisible early read |
| Bootstrap reset behaves differently than expected | **must be confirmed by probe** — I could not reach the FPL API from this environment (proxy 403). M4a's design is correct either way, but run `probe_epl_data.py` before building it. |
