# bet_priority — rank bet TYPES by structural predictability

`bet_priority` answers a different question than `niches/mlb/candidate_ranker.py`.
The candidate ranker asks *"of today's priced props, which individual bets look
strongest?"* (edge × conviction × confidence, per slate). This package asks
*"which bet TYPES are intrinsically learnable?"* — a strategic, slate-independent
ranking that decides what the engine should surface first and what a consumer
product should lead with. Keep both; they are different responsibilities.

## Why strikeouts win (the template for the scoring axes)

Pitcher strikeouts have been the system's systematic winner (the calibration
ledger shows pitcher-K underconfident — the model's number was, if anything, too
timid — while total bases ran overconfident, the loss leak). The reasons are
structural, and they define the axes every type is scored on:

1. **Single-actor skill** — a pitcher's K count depends mostly on *his* skill
   plus the opponent lineup's aggregate K-rate. It does not depend on nine
   teammates' sequencing. Contrast total bases: a hitter needs pitches to hit,
   the game to unfold, and (for hits+runs+RBIs) *other* players to be on base or
   drive him in. Fewer external actors ⇒ more predictable.
2. **Clean, dense data** — K/9 and opponent team K% are well-covered, stable,
   and available from the primary sources every scan. A type whose driving stat
   is sparse or noisy (sequencing-dependent RBI chances) scores lower.
3. **Large per-game opportunity sample** — a starter faces ~20–27 batters, so
   the Poisson mean is high and the tail is well-behaved. A batter gets ~4 PA;
   a base-stealer maybe 1–2 real steal chances. More per-game trials ⇒ less
   variance around the modeled rate.

## How the score is built

`scoring.score_bet_types()` combines:

* **Structural priors** (`DEFAULT_STRUCTURAL`) — the three axes above, scored
  0–1 per type, weighted (single-actor 0.45, opportunity sample 0.30, data
  quality 0.25). These are the *early* scores, before a type has a track record.
* **Realized feedback** — per-type ROI (`mlb_thesis.type_roi`) and calibration
  gap (`mlb_thesis.type_calibration`) from settled angles. Blended in with a
  shrinkage weight `bets / (bets + K)` (K=30), mirroring the matchup-history
  philosophy: a handful of settled bets barely moves the score; a season of them
  moves it meaningfully. This closes the loop — structural priors early,
  empirical truth later.

The output is a 0–1 `score` and a `tier` (`high` / `medium` / `low`) per type.

## How the scores are used

1. **Prioritization** — the ranking says which types the engine should surface
   (and build next) with confidence.
2. **Per-angle stamping** — the niche stamps each published angle with its
   type's `predictability_tier`/`predictability_score`
   (`stamp_predictability`), so downstream surfaces (the dashboard, the
   `output_feed` contract Parlay Bay reads) can visually downweight
   low-predictability types (e.g. total bases) instead of presenting all types
   as equals.

## Boundaries (SRA)

Pure and deterministic: no I/O, no data-source access, no Poisson math, no
market prices. It consumes numbers other modules computed (structural constants
here; settled aggregates from the thesis repo) and produces a ranking — exactly
like `candidate_ranker`, one altitude higher.
