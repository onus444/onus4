# onus4 — engine conventions

MLB / WNBA / EPL player-props analytics engine. Consumer site: Parlay Bakery
(parlaybakery.app). The product is a published, graded, honest angle.

---

## RULE 1 — Never build a fallback that fabricates

**This is the highest rule in the project. It outranks coverage, uptime,
publish volume, and test convenience.**

When a data source is cold, missing, or unmatched, the system may **degrade**.
It may never **fabricate**.

| | |
|---|---|
| **Degrade — allowed** | The estimate loses precision but is still *about this subject*. A cold opponent table yields a **1.0 multiplier** — literally "no opinion" — and the projection is still built from this player's own rate. |
| **Abstain — allowed, and preferred** | We publish nothing. Silence is always a valid answer. |
| **Fabricate — FORBIDDEN** | A number is invented that is *not about this subject* and is then presented as if it were. A player's shot rate substituted with his position's league average is fabrication: it produces a confident, specific, wrong claim about a named person. |

The test: **if this value is wrong, is it wrong in a way that says "we don't
know", or in a way that says something false about a named subject?** The
second is never shippable.

Corollaries, all load-bearing:

1. **A baseline is a shrink target, never a substitute.** Blending a thin real
   sample toward a positional prior is fine. Using the prior *as the entire
   estimate* when there is no sample is fabrication — abstain instead.
2. **Identity is a precondition, not a best effort.** If we cannot say with
   certainty which real person a row refers to, that row produces no angle and
   no grade. Never guess an identity to keep a pipeline flowing.
3. **A silent fallback is worse than a loud failure.** Every degradation must
   be *visible* — stamped on the data ledger, counted in a report, and gradeable
   by the data audit. A fallback nobody can see is indistinguishable from a bug.
4. **`0` and `None` are different.** A real, meaningful zero (0 shots, 0
   assists) must never be read as "missing", and a missing value must never be
   recorded as a zero. Check `is None` explicitly, never truthiness.
5. **Publishing less is an acceptable cost.** If enforcing this rule empties a
   board, the board was empty — we just didn't know it.

When a fallback is unavoidable, say so in the code comment, stamp it as a
layer, and make the data audit grade whether it earns its keep.

---

## RULE 2 — Single-Responsibility Architecture, everywhere

- **One file, one job.** If a module's docstring needs "and", split it.
- **Pure math is separate from I/O.** A module that computes takes rows and
  returns values; a module that fetches or persists does nothing else. The
  niche owns orchestration and is the only place they meet.
- **`props_core/` is sport-agnostic and MUST NOT import from `niches/`.**
  Enforced by `tests/test_props_core_layering.py` (string matching — avoid the
  literal phrase in comments).
- **New sport = new `LeagueSpec` + a niche package**, never a branch in shared
  code. Sport-parameterized everywhere: `{sport}_live_board`,
  `{sport}_attribution`, `memory.{sport}_thesis`, config `{sport}_*`.
- **New prop = one registry entry.** See `niches/soccer/prop_specs.py` — a
  `PropSpec` plus its vocabulary in `labels.py`. If a spec needs a genuinely
  new input, add it to `PropInputs` once and every future spec can read it.
- **Audit for god objects** when touching a large module. Orchestrators may be
  long; anything else that grew a second job gets split.

---

## Working conventions

- **Sync before you conclude anything.** `git fetch origin` first, always, and
  work from `origin/main` — it is the deployed lineage. A checkout can sit dozens
  of commits behind while looking perfectly healthy, so **absence in your working
  tree is not evidence of absence.** Before saying a file, feature, or sport
  doesn't exist, check the remote:
  `git ls-tree -r --name-only origin/main | grep -i <thing>`. (A whole sport —
  WNBA, which lives in `niches/basketball` — was once reported missing this way.)
  `.claude/hooks/session-start.sh` enforces this at session start: it
  fast-forwards a clean branch and shouts when the tree has diverged.
- **Migrations** are versioned and PRAGMA-guarded in `store/migrations.py`.
  Adding one means bumping the count assertions in the store tests.
- **Feed contract changes are additive only.** The site reads
  `output_feed/reader.py`; never remove or repurpose a field.
- **Learning loops** (all epoch-scoped, all with sample floors, train/holdout
  sign gates, hard clamps, and a config dial defaulting **OFF**):
  calibration (*how confident*), attribution (*which reasons*), data audit
  (*which raw materials*).
- **Firmness**: an angle is firm iff `calibrated_prob` is set or `firmed_at`
  is stamped. At `first_pitch − 60min` every unfirmed early read is voided.
- **Tests state a claim.** The docstring says what behaviour is guaranteed and
  why it matters — not "tests the function".
- Run the full suite before pushing. Push to the working branch **and** `main`.
