"""Discovery/parser integrity heuristics for the MLB auditor.

Single responsibility: deterministic checks that the prop DISCOVERY path isn't
silently dropping markets — followed props that never classified to a modeled
type, props parsed without a subject, props flagged ``parse_incomplete``, and
series stuck in the negative (``not_player_prop``) cache. Surfaced to the audit
sampler through ``MLBNiche.audit_heuristics`` like ``audit_checks`` — the audit
package never imports this module.
"""

from __future__ import annotations

import logging

from audit.suggestion import Suggestion
from niches.mlb.labels import PLAYER_PROP_TYPES

log = logging.getLogger(__name__)

_MODULE = "niches/mlb/discovery.py"
# Mirror of MLBPropLearner.NOT_A_PROP without importing the learner (keep the
# audit-side dependency surface minimal).
_NOT_A_PROP = "not_player_prop"


def discovery_audit_findings(memory) -> list[Suggestion]:
    """Discovery/parser findings. Best-effort; never raises."""
    if memory is None:
        return []
    try:
        followed = memory.get_followed_markets("mlb") or []
    except Exception:  # noqa: BLE001
        followed = []
    findings: list[Suggestion] = []
    findings += _unclassified_followed(followed)
    findings += _incomplete_parse(followed)
    findings += _missing_subject(followed)
    findings += _negative_cache_pressure(memory)
    return findings


def _unclassified_followed(followed: list[dict]) -> list[Suggestion]:
    bad = [m.get("market_id") for m in followed
           if (m.get("metadata") or {}).get("market_type")
           in (None, "unknown")]
    bad = [m for m in bad if m]
    if len(bad) < 2:
        return []
    return [Suggestion.create(
        category="code", severity=3,
        title="Followed MLB markets never classified to a prop type",
        description=(
            f"{len(bad)} followed MLB markets still carry market_type "
            "unknown/None — discovery parsed neither a team ticker nor a player "
            "prop. Either the LLM learner is disabled/over-budget or the series "
            "shape isn't covered by the deterministic prop parser."),
        evidence_markets=bad[:15],
        evidence_summary=f"{len(bad)} followed markets with no market_type",
        suggested_action=(
            "Confirm the prop learner is enabled and budgeted; add the series "
            "prefix to prop_ticker_patterns if its shape is known."),
        affected_niche="mlb", affected_module=_MODULE)]


def _incomplete_parse(followed: list[dict]) -> list[Suggestion]:
    bad = [m.get("market_id") for m in followed
           if (m.get("metadata") or {}).get("parse_incomplete")]
    bad = [m for m in bad if m]
    if len(bad) < 2:
        return []
    return [Suggestion.create(
        category="code", severity=3,
        title="MLB props parsed with missing fields (parse_incomplete)",
        description=(
            f"{len(bad)} followed props were stamped ``parse_incomplete`` — a "
            "required field (player or over/under line) couldn't be extracted "
            "from the ticker/title/subtitle. The model abstains on these, so "
            "they consume discovery without ever pricing."),
        evidence_markets=bad[:15],
        evidence_summary=f"{len(bad)} props flagged parse_incomplete",
        suggested_action=(
            "Inspect the cited tickers' field layout and refine the learned "
            "template (line_field) or the deterministic parser."),
        affected_niche="mlb", affected_module="niches/mlb/prop_interpreter.py")]


def _missing_subject(followed: list[dict]) -> list[Suggestion]:
    bad = []
    for m in followed:
        meta = m.get("metadata") or {}
        if meta.get("market_type") not in PLAYER_PROP_TYPES:
            continue
        if not (meta.get("subject_player_name") or meta.get("subject_player")):
            bad.append(m.get("market_id"))
    bad = [m for m in bad if m]
    if len(bad) < 2:
        return []
    return [Suggestion.create(
        category="code", severity=4,
        title="MLB props followed without a named player",
        description=(
            f"{len(bad)} followed player props have a modeled market_type but no "
            "``subject_player`` — the parser classified the shape but never "
            "captured WHO the prop is about, so resolution and pricing can't run."),
        evidence_markets=bad[:15],
        evidence_summary=f"{len(bad)} props missing subject_player",
        suggested_action=(
            "Verify the learned template's player_field/player_mode against the "
            "cited markets."),
        affected_niche="mlb", affected_module="niches/mlb/prop_interpreter.py")]


# A negative cache larger than this many series suggests the LLM matcher is too
# eager to route non-prop series to the learner (wasted classification credit).
_NEG_CACHE_ALERT = 20


def _negative_cache_pressure(memory) -> list[Suggestion]:
    repo = getattr(memory, "mlb_ticker_patterns", None)
    if repo is None or not hasattr(repo, "all"):
        return []
    try:
        patterns = repo.all() or []
    except Exception:  # noqa: BLE001
        return []
    negatives = [p for p in patterns if p.get("market_type") == _NOT_A_PROP]
    if len(negatives) < _NEG_CACHE_ALERT:
        return []
    return [Suggestion.create(
        category="config", severity=2,
        title="Large MLB series negative cache (not_player_prop)",
        description=(
            f"{len(negatives)} series are cached as ``not_player_prop`` — the "
            "discovery keyword hints are routing many non-prop series to the LLM "
            "learner before it rejects them. Each cost one classification credit; "
            "tightening KEYWORD_HINTS would save budget."),
        evidence_summary=f"{len(negatives)} negative-cached series",
        suggested_action=(
            "Review MLBDiscovery.KEYWORD_HINTS / series matcher precision so "
            "obvious non-prop series never reach the learner."),
        affected_niche="mlb", affected_module=_MODULE)]
