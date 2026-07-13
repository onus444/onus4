"""props_core — the sport-agnostic player-props quant core.

Everything here is pure logic shared by every props sport (MLB today, WNBA/NBA
next): Poisson tails, market shrinkage, edge/EV/Kelly staking, the sportsbook
and pick'em grades, honest-odds display math, the holdout-gated calibration
shift, generic outcome semantics, and the accuracy receipt shape.

Layering rule: NOTHING in this package imports from ``niches/`` — anything
sport-specific (stat labels, box-score mappings, staging rules) is passed IN as
a parameter. Each sport's niche binds its own specifics in thin shims (see
``niches/mlb/*`` re-exports), so a new sport reuses the core by construction
rather than by copy.
"""
