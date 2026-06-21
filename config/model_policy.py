"""Model selection policy: logical ROLE -> tier -> concrete model slug.

Single responsibility: decide WHICH Claude model a given logical role should
use, so no call site hardcodes a model slug. Adding an AI feature means adding a
role mapping here, never sprinkling model names across the codebase.

Resolution order for a role (first hit wins):
  1. ``ONUS4_MODEL_<ROLE>`` env override (e.g. ``ONUS4_MODEL_RESEARCH``).
  2. ``config.model_role_overrides[role]`` (explicit slug).
  3. ``audit_model`` for the audit role (back-compat with ``ONUS4_AUDIT_MODEL``).
  4. the role's tier, resolved to a slug.

Tier -> slug resolution (first hit wins):
  1. ``ONUS4_MODEL_FAST`` / ``ONUS4_MODEL_BALANCED`` / ``ONUS4_MODEL_DEEP``.
  2. ``config.model_tiers[tier]`` (explicit slug).
  3. The built-in default slug for the tier. ``deep`` tracks ``ai_model`` (the
     operator's flagship), so ``ONUS4_AI_MODEL`` still steers it; ``balanced``
     and ``fast`` are concrete, verified slugs (NOT derived from ``ai_model`` —
     family version numbers drift across Opus/Sonnet/Haiku, so deriving them
     produced invalid slugs). Change them via env or ``config.model_tiers``.
"""

from __future__ import annotations

import os

from config import cfg_get

# Logical tiers, cheapest to most capable.
_TIER_ENV = {"fast": "ONUS4_MODEL_FAST",
             "balanced": "ONUS4_MODEL_BALANCED",
             "deep": "ONUS4_MODEL_DEEP"}

# Concrete default slugs for the cheaper tiers. ``deep`` is intentionally absent:
# it tracks ``ai_model`` so the flagship stays in one place.
_DEFAULT_TIER_SLUGS = {
    "balanced": "claude-sonnet-4-6",
    "fast": "claude-haiku-4-5-20251001",
}

# Default role -> tier. Research keeps the strong-enough mid tier; the trivial,
# high-volume jobs (label classification, structured-decision formatting, cheap
# probes, web-search summarization) drop to the fast tier; the low-frequency
# auditor stays deep.
_DEFAULT_ROLE_TIERS = {
    "research": "balanced",
    "decision": "fast",
    "discovery": "fast",
    "web_search": "fast",
    "credit_probe": "fast",
    # Audit was on the Opus 'deep' tier; the auditor is low-frequency (every 4h)
    # and Sonnet is sufficient, so it rides the balanced tier to cut cost. Flip
    # back via config.model_roles['audit'] or ONUS4_MODEL_AUDIT if ever needed.
    "audit": "balanced",
}

# Rough per-call dollar estimates by tier for the budget guard. These are
# accumulated PER model invocation inside a tool loop (a research pass makes
# several), so they must reflect a single cached-prompt call, not a whole turn.
# The old values (balanced 0.01) under-counted a multi-tool research pass by
# ~10x, so the daily soft cap never tripped during a runaway. Tune precisely via
# config.llm_est_cost_usd_by_tier once real invoice numbers are known.
_DEFAULT_TIER_COST = {"fast": 0.005, "balanced": 0.04, "deep": 0.12}

_DEFAULT_BASE_MODEL = "claude-opus-4-8"


def tier_for(config, role: str) -> str:
    """The tier a role resolves to (config override, else built-in default)."""
    roles = cfg_get(config, "model_roles", {}) or {}
    return roles.get(role) or _DEFAULT_ROLE_TIERS.get(role, "balanced")


def _tier_slug(config, tier: str) -> str:
    """The concrete model slug for a tier."""
    env = os.environ.get(_TIER_ENV.get(tier, ""))
    if env:
        return env
    tiers = cfg_get(config, "model_tiers", {}) or {}
    if tiers.get(tier):
        return tiers[tier]
    if tier in _DEFAULT_TIER_SLUGS:
        return _DEFAULT_TIER_SLUGS[tier]
    # deep (and any unknown tier) tracks the operator's flagship slug.
    return cfg_get(config, "ai_model", _DEFAULT_BASE_MODEL) or _DEFAULT_BASE_MODEL


def model_for(config, role: str) -> str:
    """The concrete model slug to use for a logical role."""
    env = os.environ.get(f"ONUS4_MODEL_{role.upper()}")
    if env:
        return env
    overrides = cfg_get(config, "model_role_overrides", {}) or {}
    if overrides.get(role):
        return overrides[role]
    # Back-compat: ONUS4_AUDIT_MODEL / config.audit_model still drives the
    # auditor. It defaults to ai_model (Opus), which is the deep tier anyway.
    if role == "audit":
        audit_model = cfg_get(config, "audit_model", None)
        if audit_model:
            return audit_model
    return _tier_slug(config, tier_for(config, role))


def cost_for(config, role: str) -> float:
    """Approximate USD per call for a role's tier — feeds the budget guard."""
    by_tier = cfg_get(config, "llm_est_cost_usd_by_tier", {}) or {}
    tier = tier_for(config, role)
    if tier in by_tier:
        try:
            return float(by_tier[tier])
        except (TypeError, ValueError):
            pass
    if tier in _DEFAULT_TIER_COST:
        return _DEFAULT_TIER_COST[tier]
    return float(cfg_get(config, "llm_est_cost_per_call_usd", 0.01))
