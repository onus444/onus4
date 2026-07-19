# The Data Audit — grading the RAW MATERIALS, not just the reasoning

*Phase plan (D1–D6). Status: **BUILT** (all phases shipped; the D5
data-confidence dial is OFF per sport until the audit's verdicts hold stable
across weekly autopsies).*

Where things live: `props_core/data_audit.py` (pure math + the bounded
confidence penalty), `niches/mlb/data_ledger.py` + `niches/basketball/
data_ledger.py` (the `layers_present` stamps), `props_core/data_audit_cycle.py`
(nightly run → `{sport}_data_audit`), the data section in
`props_core/autopsy.py` (weekly Discord), the layers block in
`scripts/attribution_status.py` (the readiness probe), the dial application at
each sport's thesis-assembly seam, and `engine/hypothesis_notes.py` (weekly
LLM research leads to the system channel, budget-gated, quarantined from
pricing). Flags: `{sport}_data_confidence_enabled` (default OFF),
`hypothesis_notes_enabled` (default ON). Note: `layers_present` rides the
evidence object as its one documented non-numeric field — additive; the site
ignores it.

## The idea in one paragraph

The engine now has three kinds of self-knowledge: HOW CONFIDENT to be
(calibration shifts), WHICH REASONS to trust (the attribution loop), and — the
gap this plan fills — WHICH DATA to trust. Every angle is priced from a stack
of data layers (Statcast, consensus lines, umpire, gamelogs, injuries, usage,
…), some present, some missing, none of it ever graded. MLB already *stamps*
which layers were present per angle (`enrichment_present` /
`missing_layers`) — the record exists; nobody has ever crossed it with
outcomes. The data audit is that cross: per layer, compare settled calls made
WITH it vs WITHOUT it, surface the gaps that correlate with misses as a ranked
data wishlist, and (later, flag-gated) let the evidence set the confidence
penalty for missing data instead of hand-tuned faith — including the honest
budget question: which paid data is actually earning its cost.

## The pipeline in one line

**D2 records → D1/D3 measure → D4 reports → D5 acts → D6 speculates.**
Each phase is one module with one job; measurement can never quietly become
action because action lives behind its own per-sport flag, exactly like the
attribution dial.

## What already exists (so we don't rebuild it)

- MLB evidence stamps `enrichment_present`, `validation_flags`,
  `missing_layers` per angle — described in-code as a wishlist surface, never
  measured against outcomes.
- `engine/confidence.py` takes `optional_features_present` with HAND-TUNED
  weights — D5 replaces faith with receipts at this exact seam.
- `settled_with_evidence` (results ⨝ evidence by angle_id, sport+epoch
  scoped) — the same read the attribution loop grades from carries the layer
  stamps once D2 normalizes them.
- The nightly once-per-day compute pattern (`attribution_cycle`), the weekly
  Discord autopsy, and `scripts/attribution_status.py` — D3/D4 extend these
  rather than invent parallel machinery.

## The phases

### D1 — `props_core/data_audit.py` (pure math, no I/O)

**Single responsibility:** turn `(settled rows + their layer stamps)` into a
per-layer report. For each layer, within each market type (the confounding
control): `{layer, present_n, absent_n, present_hit, absent_hit, delta,
miss_missing_rate, hit_missing_rate}` — and a `verdict`
(**load_bearing** / **neutral** / **inert**) only past a sample floor on BOTH
cells (n ≥ 40 present AND n ≥ 40 absent) and only when the delta's sign holds
on a train/holdout split. A layer that is always present (or always absent)
gets honest counts and NO verdict — there is nothing to compare.
Pure functions, synthetic-row tests, same discipline as `attribution.py`.

### D2 — the data ledger: one shared `layers_present` stamp

**Single responsibility:** make the record exist, identically shaped, in both
sports. A documented set of layer names (the data vocabulary) written into
each angle's evidence at build time:

- MLB: mostly an adapter over the stamps it already writes
  (statcast, pitch_mix, umpire, park, platoon, consensus_line, lineup,
  matchup_history, rolling_form, injury).
- WNBA: stamps its own (gamelog_depth, stat_env_source, consensus_line,
  injuries, usage_official, odds_board, schedule).

Additive keys in the internal evidence dict; the public feed contract is
untouched (this is operator-facing bookkeeping, not a site surface).

### D3 — the nightly compute → `{sport}_data_audit`

**Single responsibility:** run D1 over the settled sample once per Central day
per sport and persist `{as_of, date_ct, epoch, layers: [...]}` — a sibling of
`{sport}_attribution`, riding the same `settled_with_evidence` read and the
same once-daily guard pattern. The niche supplies sport + epoch; everything
else is shared, so a future sport inherits the audit by stamping D2.

### D4 — the surfaces (report-only, operator-only)

**Single responsibility:** tell the operator, never the customer.
- A **data section in the weekly Discord autopsy**: the layer scorecard plus
  the wishlist — "misses were missing consensus_line at 3× the rate of hits"
  — ranked by measured impact.
- A **layers block in `scripts/attribution_status.py`** so the Railway probe
  shows data readiness beside factor readiness.
Nothing here reaches the feed or the site. NOT a `track_record` field.

### D5 — agency (config-gated, default OFF, per sport)

**Single responsibility:** act on proven verdicts — the only phase that
changes behavior.
- `{sport}_data_confidence_enabled`: a missing **load_bearing** layer applies
  an evidence-sized confidence penalty at the `compute_confidence` seam
  (replacing the hand-tuned weight for that layer), bounded and clamped.
- An **inert-layer list** in the audit state: layers proven to move nothing —
  the operator's (and later the spend logic's) candidate list for dropping a
  fetch, a credit, or a dependency. Advisory first; any automatic spend change
  is its own later decision.
Flip rule mirrors the attribution dial: stable verdicts across 2–3 weekly
autopsies, then one sport at a time.

### D6 — (optional, later) LLM hypothesis notes

**Single responsibility:** read the D3/D4 tables once a week and file
*suggestions to the operator* in the autopsy ("misses cluster where gamelogs
are short AND the line came from the fallback source — consider X").
Hypotheses for human judgment; never wired into pricing or data wiring.
Same quarantine rule as the attribution loop's narrative layer.

## Guardrails (why this won't fool itself)

1. **Confounding is the #1 threat**: data is not missing at random (Statcast
   is missing for obscure players, who also get thin lines). Mitigations:
   deltas computed WITHIN market type only, dual-cell sample floors, holdout
   sign agreement, and report-only weeks before any flag flips.
2. **No verdict without a real comparison** — always-present and
   always-absent layers report counts only.
3. **Measurement and action are different modules with different flags** —
   D1–D4 cannot change a published number; only D5 can, and it ships OFF.
4. **Epoch-scoped for WNBA** — a rebuilt model never inherits a dead model's
   data verdicts.
5. **Operator-only surfaces** — none of this reaches the customer feed; the
   site contract is untouched end to end.

## What this does per sport

- **MLB now:** the presence stamps are already in months of settled history —
  unlike factor attribution, much of the audit BACK-FILLS immediately.
  First expected findings: whether consensus-line presence is as load-bearing
  as the funnel assumes, and whether any paid layer is inert (the direct
  "is the $30 plan earning its cost, layer by layer" answer).
- **WNBA now:** D2 stamping starts its clock; verdicts build over weeks.
  The immediate value is the wishlist: whether its projection misses
  (78 of 80!) correlate with thin gamelogs / fallback stat-env — which feeds
  directly into aiming epoch 3.
- **Over time:** the three loops together triage every miss: wrong confidence
  (calibration), wrong reasoning (attribution), or wrong/missing raw material
  (data audit) — and each has its own named fix.
- **Future sports:** stamp D2's vocabulary and the whole audit exists on
  day one.

## What does NOT change

- The v1 feed contract and every site surface: byte-identical. This plan has
  NO customer-facing component.
- No pricing, confidence, or spend change until a `{sport}_data_confidence_
  enabled` flag is deliberately flipped — and none exists until D5.

## Rollout order

D1 → D2 → D3 → D4 in one push (record + measure + report, zero behavior
change) → watch 2–3 weekly autopsies alongside the attribution verdicts →
D5 per sport on stable evidence → D6 whenever it's wanted.
