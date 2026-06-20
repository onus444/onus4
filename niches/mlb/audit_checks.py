"""MLB niche audit heuristics — player / team / game / prop integrity police.

Single responsibility: deterministic checks that the bot is pricing the RIGHT
player on the RIGHT team for TODAY's game and that standing recommendations
translate to logical prop opportunities. Called from the generic audit sampler
via ``MLBNiche.audit_heuristics`` — the audit package never imports this module.
"""

from __future__ import annotations

import json
import logging
import time

from audit.suggestion import Suggestion
from niches.mlb.discovery_audit import discovery_audit_findings
from niches.mlb.labels import PLAYER_PROP_TYPES

log = logging.getLogger(__name__)

_MODULE = "niches/mlb/validation.py"


def mlb_audit_heuristics(memory, ledger) -> list[Suggestion]:
    """Return MLB-specific audit findings. Best-effort; never raises."""
    findings: list[Suggestion] = []
    now = time.time()
    since = now - 7 * 86400
    try:
        recent = ledger.recent_predictions_with_ai("mlb", since=since, limit=500)
    except Exception:  # noqa: BLE001
        recent = []
    try:
        followed = memory.get_followed_markets("mlb") if memory else []
    except Exception:  # noqa: BLE001
        followed = []

    findings += _orphan_game_predictions(recent)
    findings += _unresolved_player_identity(recent)
    findings += _scratched_with_standing_bet(recent, memory)
    findings += _unconfirmed_lineup_high_conf(recent)
    findings += _followed_props_off_slate(followed)
    findings += _validation_flag_patterns(recent)
    findings += discovery_audit_findings(memory)
    findings += _settlement_misassociation(memory)
    return findings


def _features(row: dict) -> dict:
    raw = row.get("features_json")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _orphan_game_predictions(recent: list[dict]) -> list[Suggestion]:
    bad = []
    for r in recent:
        feats = _features(r)
        mtype = feats.get("market_type") or ""
        if mtype not in PLAYER_PROP_TYPES:
            continue
        if not feats.get("matched_game_pk"):
            bad.append(r)
    if len(bad) < 2:
        return []
    markets = [r.get("market_id") for r in bad[:15] if r.get("market_id")]
    return [Suggestion.create(
        category="code", severity=4,
        title="MLB props priced without a matched game",
        description=(
            f"{len(bad)} recent MLB player-prop predictions lack "
            "``matched_game_pk`` in features — the prop may be tied to the "
            "wrong day or no real game. The niche should abstain when "
            "``mlb_require_slate_game`` is on; verify prop_game resolution "
            "and validation stamps."),
        evidence_markets=markets,
        evidence_summary=f"{len(bad)} predictions missing matched_game_pk",
        suggested_action=(
            "Ensure resolve_prop_game runs before predict and "
            "build_validation_patch stamps matched_game_pk into features."),
        affected_niche="mlb", affected_module=_MODULE)]


def _unresolved_player_identity(recent: list[dict]) -> list[Suggestion]:
    bad = [r for r in recent if not _features(r).get("subject_player_id")]
    if len(bad) < 3:
        return []
    markets = [r.get("market_id") for r in bad[:15] if r.get("market_id")]
    return [Suggestion.create(
        category="data_source", severity=3,
        title="MLB props priced without resolved player id",
        description=(
            f"{len(bad)} recent MLB predictions have no "
            "``subject_player_id`` — lineup, rolling form, and scratch checks "
            "cannot run reliably. Warm the mlb_players store or fix name "
            "resolution in prop_enrichment._ensure_subject_id."),
        evidence_markets=markets,
        evidence_summary=f"{len(bad)} predictions missing subject_player_id",
        suggested_action="Audit player_knowledge resolution and store coverage.",
        affected_niche="mlb", affected_module="niches/mlb/player_knowledge.py")]


def _scratched_with_standing_bet(recent: list[dict],
                               memory) -> list[Suggestion]:
    if memory is None:
        return []
    bad: list[str] = []
    for r in recent[:100]:
        feats = _features(r)
        if not feats.get("player_scratched"):
            continue
        mid = r.get("market_id")
        if not mid:
            continue
        try:
            dec = memory.decisions.get_latest_decision(mid)
        except Exception:  # noqa: BLE001
            dec = None
        if dec and str(dec.get("direction", "")).upper() in ("YES", "NO"):
            bad.append(mid)
    if not bad:
        return []
    return [Suggestion.create(
        category="code", severity=5,
        title="Standing BET on scratched MLB player prop",
        description=(
            f"{len(bad)} market(s) have a committed YES/NO decision while the "
            "latest prediction features mark the subject scratched or not in "
            "the confirmed lineup. The niche should abstain on scratches — "
            "decisions may need rotation or manual review."),
        evidence_markets=bad[:15],
        evidence_summary=f"{len(bad)} scratched props with standing bets",
        suggested_action=(
            "Verify is_scratched veto in niche.predict and re-run decisions "
            "after lineup posts."),
        affected_niche="mlb", affected_module="niches/mlb/lineup.py")]


def _unconfirmed_lineup_high_conf(recent: list[dict]) -> list[Suggestion]:
    bad = []
    for r in recent:
        feats = _features(r)
        if feats.get("market_type") not in ("player_home_run", "player_hits"):
            continue
        if feats.get("lineup_confirmed"):
            continue
        conf = r.get("confidence")
        if conf is not None and float(conf) >= 0.65:
            bad.append(r)
    if len(bad) < 2:
        return []
    markets = [r.get("market_id") for r in bad[:15] if r.get("market_id")]
    return [Suggestion.create(
        category="prompt", severity=3,
        title="High-confidence batter props without confirmed lineup",
        description=(
            f"{len(bad)} recent batter props were priced at confidence ≥0.65 "
            "without ``lineup_confirmed`` — PA estimates may be wrong and "
            "scratches undetected. AI should lower confidence or null-adjust "
            "until the card posts."),
        evidence_markets=markets,
        evidence_summary=f"{len(bad)} high-conf unconfirmed lineup props",
        suggested_action=(
            "Gate high confidence on lineup_confirmed for batter props or "
            "enforce abstention until card posts."),
        affected_niche="mlb", affected_module="niches/mlb/researcher_prompt.py")]


def _followed_props_off_slate(followed: list[dict]) -> list[Suggestion]:
    off = []
    for m in followed or []:
        meta = m.get("metadata") or {}
        if meta.get("market_type") not in PLAYER_PROP_TYPES:
            continue
        if not meta.get("matched_game_pk"):
            off.append(m.get("market_id"))
    if len(off) < 2:
        return []
    return [Suggestion.create(
        category="code", severity=4,
        title="Followed MLB props not tied to today's slate",
        description=(
            f"{len(off)} followed player props have no ``matched_game_pk`` in "
            "stored metadata — they may be far-future or mis-associated. The "
            "live board lists these under 'unmatched'; they should not receive "
            "actionable decisions until a game resolves."),
        evidence_markets=[x for x in off[:15] if x],
        evidence_summary=f"{len(off)} followed props off-slate",
        suggested_action=(
            "Unfollow or re-resolve via prop_game; verify ticker game_date."),
        affected_niche="mlb", affected_module="niches/mlb/prop_game.py")]


def _settlement_misassociation(memory) -> list[Suggestion]:
    """Surface accumulated post-settlement mis-associations (a settled prop whose
    subject never appeared in the matched game's box score). Reads the bounded
    log ``settlement_audit`` persisted in system_state — no box-score I/O here."""
    if memory is None:
        return []
    try:
        from niches.mlb.settlement_audit import STATE_KEY
        state = memory.system.get_system_state(STATE_KEY) or {}
    except Exception:  # noqa: BLE001
        return []
    findings = [f for f in (state.get("findings") or []) if isinstance(f, dict)]
    if len(findings) < 2:
        return []
    by_issue: dict[str, list[str]] = {}
    for f in findings:
        by_issue.setdefault(str(f.get("issue")), []).append(f.get("market_id"))
    markets = [m for f in findings for m in [f.get("market_id")] if m]
    issues = ", ".join(f"{k}×{len(v)}" for k, v in by_issue.items())
    return [Suggestion.create(
        category="code", severity=5,
        title="Settled MLB props mis-associated to game/player",
        description=(
            f"{len(findings)} settled props failed the post-settlement box-score "
            f"check ({issues}) — the subject wasn't in the matched game's box "
            "score, or the prop settled with no resolved game/player. The model "
            "priced these on the wrong game or wrong player; resolution "
            "(prop_game/game_disambiguation) needs review."),
        evidence_markets=[m for m in markets[:15] if m],
        evidence_summary=f"{len(findings)} settlement mis-associations: {issues}",
        suggested_action=(
            "Review game_disambiguation abstention and roster_context team "
            "resolution for the cited markets; clear settlement_audit state "
            "after the fix."),
        affected_niche="mlb",
        affected_module="niches/mlb/settlement_audit.py")]


def _validation_flag_patterns(recent: list[dict]) -> list[Suggestion]:
    flagged: dict[str, list[str]] = {}
    for r in recent:
        feats = _features(r)
        for flag in feats.get("validation_flags") or []:
            flagged.setdefault(str(flag).split(":")[0], []).append(
                r.get("market_id") or "")
    findings: list[Suggestion] = []
    thin = [m for m in flagged.get("thin_enrichment", []) if m]
    if len(thin) >= 5:
        findings.append(Suggestion.create(
            category="data_source", severity=2,
            title="MLB props pricing with thin enrichment layers",
            description=(
                f"{len(thin)} recent predictions flagged "
                "``thin_enrichment`` — one or more expected layers (lineup, "
                "Statcast, umpire, rolling) were absent at predict time. "
                "Props may still price but with weaker edge detection."),
            evidence_markets=thin[:15],
            evidence_summary=f"{len(thin)} thin-enrichment predictions",
            suggested_action=(
                "Check pybaseball, Stats API, and lineup post timing for gaps."),
            affected_niche="mlb",
            affected_module="niches/mlb/prop_enrichment.py"))
    return findings
