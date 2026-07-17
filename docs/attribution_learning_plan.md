# The Attribution Loop — learning WHY we hit and WHY we miss

*Phase plan (A1–A6). Status: **BUILT** (all phases shipped; the A5 feedback
dial is OFF per sport until the report has looked stable for a few weeks).*

*A6 amendment (operator decision): the weekly self-audit posts to the SYSTEM
Discord channel as a deterministic report — the factor scorecard + the week's
worst misses audited one angle at a time (player, call, actual, the factors
that built it). The per-angle specifics ARE the improvement feed; no LLM prose
sits between the operator and the record. The customer-facing site surface
stays exactly the `track_record.attribution` scorecard — internal engine
detail (dampeners, trust cuts, the autopsy) never reaches the feed.*

Where things live: `props_core/attribution.py` (pure math),
`props_core/attribution_cycle.py` (nightly run → `{sport}_attribution`),
`OutputFeedRepo.settled_with_evidence` (the results⨝evidence read),
`output_feed/reader.py::_attribution` (the feed slice),
`niches/basketball/thesis.py` (the dial's application point),
`props_core/autopsy.py` (the weekly system-channel post). Flags:
`{sport}_attribution_feedback_enabled` (default OFF),
`{sport}_autopsy_enabled` (default ON).

## The idea in one paragraph

Today the engine learns **how confident to be** (the calibration shifts: "we
keep saying 62% on total bases and it lands 55% — dial it down"). It does NOT
learn **which of its own ingredients to trust**. Every published angle already
stores the exact reasons it was made (`evidence_json`: the opponent-matchup
factor, the usage bump, pace, rest, venue, blowout risk, steam). Every settled
angle already stores what happened (`projection_error`, `cleared_by`, hit or
miss, grade, epoch) — and the two join by `angle_id`. **No component ever
crosses them.** The attribution loop is that cross: group the hits together,
group the misses together, and ask "when the usage-bump reason fired, did we
win more or less than we predicted?" — then feed the answer back into the next
angle, and show it to the customer as proof the model audits itself.

## Why this helps (plain terms)

- **Faster learning per settled angle.** A settled angle currently teaches the
  system one bit ("hit/miss for this market type"). With attribution it also
  teaches "the pace reason was load-bearing and it lied" — several lessons per
  result. That matters most exactly where results are scarce (WNBA).
- **Fixes causes, not symptoms.** Calibration can only shrink confidence after
  the damage shows up in aggregate. Attribution finds the specific broken
  ingredient (e.g. "rest factor is worthless for threes") and turns THAT down,
  which is a better fix than making everything more timid.
- **A trust story for the product.** Before podcast advertising, the site can
  show a "What the model has learned" panel with real numbers — "usage-bump
  angles: 64% hit rate on 87 calls, beating our own forecast." Nobody selling
  picks shows their own miss autopsy. That is a differentiator.
- **Free for every future sport.** The loop reads the shared evidence shape
  (`output_feed/evidence.py`) and settled results — both sport-agnostic. NBA,
  NFL, anything added later gets the whole loop the day it stamps evidence,
  with zero new attribution code.

## What already exists (so we don't rebuild it)

| Loop | What it learns | Level |
|---|---|---|
| `props_core/calibration_shift.py` | per-market-type + per-side probability nudges, holdout-gated | outcome |
| `niches/basketball/minutes_accountability.py` | minutes projection bias → bounded correction | ONE cause, hand-built |
| `bet_priority/` | which bet TYPES are structurally predictable | market |
| `niches/mlb/clv.py` | did our price beat the close | market-relative |
| `track_record` (by_grade / by_pickem_tier / minutes_accuracy) | display segments | display |

The gap: nothing reads `evidence_json` against outcomes. `features_json` on the
MLB ledger was explicitly stored "for eventual retraining" and is still unread.
Attribution is the first consumer of the data we've been saving all along.

---

## The phases (each one thing, in dependency order)

### A1 — `props_core/attribution.py` (pure math, no I/O)

**Single responsibility:** turn `(settled rows + their evidence)` into a
per-factor reliability report, using the same discipline `calibration_shift`
already proved out.

- Input: rows shaped `{market_type, side, model_prob, outcome, projection_error,
  cleared_by, evidence: {...factors}}`.
- For each factor key in the shared evidence shape: split rows into **fired**
  (factor deviated materially from neutral, same 2% threshold `drivers.py`
  uses) vs **didn't fire**. One factor at a time — marginal analysis, never
  combinations (combinations divide the sample into noise).
- Per factor, report: `n`, predicted hit rate, realized hit rate, `gap`
  (realized − predicted), and a `verdict`: **earning** (beats forecast),
  **neutral**, or **unreliable** (misses forecast) — verdicts only past a
  sample floor (n ≥ 60) AND only when the split survives the same train/holdout
  Brier gate calibration uses. Below the floor: verdict absent, report only.
- Also emits the learned **dampener** per unreliable factor: a weight
  `w ∈ [0.5, 1.0]` applied as `f' = 1 + w·(f − 1)` — i.e. the factor keeps its
  direction but claims less. Never inverted, never zeroed, floor 0.5.
- **Miss taxonomy** (from fields already on every result, no new data):
  - *projection miss*: our projected stat was on the wrong side of the line
    (the model was wrong) vs *line miss*: projection was right-side but the
    outcome flipped (variance / line placement).
  - *near miss*: `cleared_by` within one stat unit vs *blowout miss*.
  These are different diseases — the report counts each per sport.
- Pure functions, fully unit-testable with synthetic rows.

### A2 — the repo read: results joined to their reasons

**Single responsibility:** one SQL read.
`OutputFeedRepo.settled_with_evidence(sport, epoch=None, limit=800)` — join
`angle_results` to `output_feed_angles` on `angle_id`, return the A1 input
shape (evidence JSON parsed, epoch-scoped for WNBA the same way
`settled_sample` already is). No math here; no I/O in A1 — the seam stays
clean.

### A3 — the nightly compute + storage

**Single responsibility:** run A1 over A2 once a day per sport and persist.
A small shared runner (`props_core` caller pattern, same as CLV's once-daily
guard) invoked from each niche's cycle:

- writes `{sport}_attribution` to system_state:
  `{as_of, epoch, factors: [...], misses: {...}}`
- the niche supplies only its sport key + epoch — the compute is 100% shared,
  which is what makes future sports free.

### A4 — the feed surface (additive, v1 untouched)

**Single responsibility:** serialize what A3 stored.
`track_record.attribution` in the reader (sport-scoped like the rest of
track_record):

```json
"attribution": {
  "as_of": "2026-07-17T09:00:00Z",
  "factors": [
    {"key": "usage", "label": "Usage bump", "n": 87,
     "predicted": 0.60, "realized": 0.64, "gap": 0.04, "verdict": "earning"},
    {"key": "pace", "label": "Pace", "n": 64,
     "predicted": 0.61, "realized": 0.52, "gap": -0.09, "verdict": "unreliable"}
  ],
  "misses": {"n": 41, "projection_misses": 24, "line_misses": 17,
             "near_misses": 12, "blowout_misses": 9}
}
```

`null` until a sport has any settled sample. Every existing field byte-identical
— additive only, same rule as always.

### A5 — the feedback dial (the actual learning speed-up)

**Single responsibility:** apply the A1 dampeners to the NEXT angle's factors.
Wired into the build context (where `minutes_correction` already lands), so the
correction happens **upstream** at the ingredient — and the downstream
calibration shift then corrects whatever bias remains. Upstream-then-downstream
is the same coexistence minutes accountability already proved; it prevents
double-counting.

- Config-gated per sport: `{sport}_attribution_feedback_enabled`, **default
  OFF**. We ship A1–A4 first, watch the report for 2–3 weeks, and flip the
  flag only when the verdicts look stable. The report is useful on day one;
  the dial earns its way in.
- Every dampener it applies is visible in the angle's evidence (the site's
  "why" chips show the trimmed factor), so the feedback is never invisible.

### A6 — (optional, later) LLM miss-narratives

**Single responsibility:** once a week, hand the worst misses + their evidence
to the researcher LLM and file the narrative ("the model keeps trusting rest
factors on the second night of road back-to-backs") as an **audit Suggestion**
— the existing `audit/suggestion.py` surface, read by a human. Never wired into
pricing: nondeterministic output stays out of the money path, permanently.

---

## Guardrails (why this won't overfit itself)

1. **Sample floors** — no verdict below n=60 per factor per sport; report-only.
2. **Holdout gate** — a dampener applies only if it improves Brier on held-out
   settled rows (reused from `calibration_shift`, already battle-tested).
3. **Hard clamps** — dampeners bounded [0.5, 1.0]; a factor can be trusted
   less, never flipped or silenced.
4. **One factor at a time** — marginal analysis only; no combination cells.
5. **Epoch-scoped** — WNBA reads only current-epoch results, so a model rebuild
   never learns from a dead model's mistakes.
6. **Feedback behind a default-off flag** — the report runs for weeks before a
   single number in production moves.

## What this does per sport

- **MLB now:** the biggest settled sample (hundreds of rows, features stored
  since migration 31). Verdicts arrive fastest here; the miss taxonomy will
  immediately say whether MLB misses are projection misses or line misses —
  which decides where the next modeling hour goes.
- **WNBA now:** thin epoch-2 sample means report-only at first — but that's
  the point: the panel shows honest small-n numbers, and each settled angle
  now teaches several lessons instead of one. The factors WNBA just gained
  (per-stat opponent env, usage v2, pace, rest, venue) get individually graded
  instead of trusted on faith.
- **Over time:** factors that earn "unreliable" verdicts either get dampened
  (A5) or become the shortlist for the next model epoch's rebuild. The loop
  turns the vague "improve the model" into a ranked to-do list with evidence.
- **Future sports (NBA, etc.):** stamp evidence in the shared shape (already
  required by the drivers/chips work) and the entire loop — report, feed
  panel, dampeners — exists on day one of the new sport.

## What does NOT change

- The v1 feed contract: byte-identical; `attribution` is additive under
  `track_record`.
- No pricing/probability change until the A5 flag is flipped per sport.
- No new data sources, no new fetches — this reads only what settling already
  stores.

---

## Site-side prompt (send AFTER A4 ships)

> The engine feed has one additive field: `track_record.attribution`
> (sport-scoped like the rest of track_record; `null` until that sport has a
> settled sample). Shape:
>
> `factors[]`: `{key, label, n, predicted, realized, gap, verdict}` —
> `verdict` is `"earning" | "neutral" | "unreliable"` and is ABSENT until the
> factor has a real sample (render no badge in that case, just the numbers).
> `predicted`/`realized` are hit rates in [0,1]; `gap` = realized − predicted.
>
> `misses`: `{n, projection_misses, line_misses, near_misses, blowout_misses}`.
>
> Build a **"What the model has learned"** panel (account-gated is fine):
> 1. One row per factor: the label, `realized` as the headline percentage,
>    `n` as "on N calls", and a small up/down badge from `verdict`
>    ("beating its own forecast" / "under review"). Show `unreliable`
>    factors too — the honesty IS the feature.
> 2. A one-line miss autopsy: "Of our last N misses, X were projection
>    misses, Y were line misses; Z were near-misses." Plain language.
> 3. These chips share `key` with the existing per-angle `drivers[]` chips —
>    link them: tapping a driver chip on an angle can show that factor's
>    track record.
> Everything is additive; nothing existing changes. Both sports send the same
> shape; WNBA will be small-n at first — render honest small samples, don't
> hide them.

## Rollout order

A1 → A2 → A3 → A4 (one push: report + feed, zero behavior change) →
site prompt → watch 2–3 weeks → A5 per sport (flag flip, WNBA first since its
factors are newest) → A6 whenever it's wanted.
