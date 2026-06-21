"""Sprint 16: model tiering policy.

A logical ROLE resolves to a concrete model slug via tier defaults, with env and
config overrides, and back-compat with the legacy ai_model / audit_model knobs.
"""

import pytest

from config import model_policy

# Every env knob the resolver consults — cleared so tests see pure defaults.
_ENV_KNOBS = [
    "ONUS4_MODEL_FAST", "ONUS4_MODEL_BALANCED", "ONUS4_MODEL_DEEP",
    "ONUS4_MODEL_RESEARCH", "ONUS4_MODEL_DECISION", "ONUS4_MODEL_DISCOVERY",
    "ONUS4_MODEL_WEB_SEARCH", "ONUS4_MODEL_CREDIT_PROBE", "ONUS4_MODEL_AUDIT",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for knob in _ENV_KNOBS:
        monkeypatch.delenv(knob, raising=False)


def test_default_tier_slugs(config):
    # balanced/fast are concrete verified slugs; deep tracks ai_model.
    config.ai_model = "claude-opus-4-8"
    assert model_policy.model_for(config, "research") == "claude-sonnet-4-6"
    assert model_policy.model_for(config, "discovery") == \
        "claude-haiku-4-5-20251001"
    assert model_policy.model_for(config, "web_search") == \
        "claude-haiku-4-5-20251001"
    assert model_policy.model_for(config, "decision") == \
        "claude-haiku-4-5-20251001"
    assert model_policy.model_for(config, "credit_probe") == \
        "claude-haiku-4-5-20251001"


def test_audit_role_stays_deep(config):
    # audit_model defaults to ai_model (Opus) — the deep tier.
    config.ai_model = "claude-opus-4-8"
    config.audit_model = "claude-opus-4-8"
    assert model_policy.model_for(config, "audit") == "claude-opus-4-8"


def test_deep_tracks_ai_model(config):
    # Changing the flagship slug flows through to the deep tier only.
    config.ai_model = "claude-opus-5-2"
    config.audit_model = "claude-opus-5-2"
    assert model_policy.model_for(config, "audit") == "claude-opus-5-2"
    # The cheaper tiers are fixed and do NOT follow ai_model.
    assert model_policy.model_for(config, "research") == "claude-sonnet-4-6"
    assert model_policy.model_for(config, "discovery") == \
        "claude-haiku-4-5-20251001"


def test_per_role_env_override_wins(config, monkeypatch):
    monkeypatch.setenv("ONUS4_MODEL_RESEARCH", "claude-custom-research")
    assert model_policy.model_for(config, "research") == "claude-custom-research"


def test_tier_env_override(config, monkeypatch):
    monkeypatch.setenv("ONUS4_MODEL_BALANCED", "claude-sonnet-pinned")
    assert model_policy.model_for(config, "research") == "claude-sonnet-pinned"
    # Other tiers unaffected.
    assert model_policy.model_for(config, "discovery") == \
        "claude-haiku-4-5-20251001"


def test_config_role_tier_override(config):
    config.model_roles = {"research": "deep"}
    config.ai_model = "claude-opus-4-8"
    assert model_policy.model_for(config, "research") == "claude-opus-4-8"


def test_config_tier_slug_override(config):
    config.model_tiers = {"fast": "claude-haiku-pinned"}
    assert model_policy.model_for(config, "discovery") == "claude-haiku-pinned"
    # balanced still its default when only fast is overridden.
    assert model_policy.model_for(config, "research") == "claude-sonnet-4-6"


def test_config_role_explicit_slug_override(config):
    config.model_role_overrides = {"research": "claude-explicit"}
    assert model_policy.model_for(config, "research") == "claude-explicit"


def test_audit_model_backcompat(config):
    # Setting audit_model (e.g. via ONUS4_AUDIT_MODEL) still steers the auditor.
    config.audit_model = "claude-sonnet-cheap-audit"
    assert model_policy.model_for(config, "audit") == "claude-sonnet-cheap-audit"


def test_cost_by_tier_defaults(config):
    assert model_policy.cost_for(config, "research") == 0.04   # balanced
    assert model_policy.cost_for(config, "discovery") == 0.005  # fast
    assert model_policy.cost_for(config, "audit") == 0.04       # balanced now


def test_cost_by_tier_config_override(config):
    config.llm_est_cost_usd_by_tier = {"fast": 0.001, "balanced": 0.02,
                                       "deep": 0.10}
    assert model_policy.cost_for(config, "research") == 0.02
    assert model_policy.cost_for(config, "decision") == 0.001


def test_ai_model_only_affects_deep(config):
    # An arbitrary flagship slug steers deep/audit but never the fixed tiers.
    config.ai_model = "some-other-flagship"
    config.audit_model = "some-other-flagship"
    assert model_policy.model_for(config, "audit") == "some-other-flagship"
    assert model_policy.model_for(config, "research") == "claude-sonnet-4-6"
    assert model_policy.model_for(config, "discovery") == \
        "claude-haiku-4-5-20251001"


def test_none_config_is_safe():
    # model_for must never raise on a None config (cfg_get defaults apply).
    assert model_policy.model_for(None, "research") == "claude-sonnet-4-6"
    # Audit now rides the balanced tier (Sonnet) rather than deep (Opus).
    assert model_policy.model_for(None, "audit") == "claude-sonnet-4-6"
