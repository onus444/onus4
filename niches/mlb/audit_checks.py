"""MLB niche audit heuristics — angle-quality police.

Single responsibility: deterministic checks that the niche is doing its real job
well — making accurate, data-backed player-performance ANGLES (theses), graded on
the box score. It reads the angle ledger (``mlb_thesis``) for calibration and
accuracy, and the angle evidence for data completeness. The legacy Kalshi-
prediction checks (pricing the right market, market quotes, AI refinement) only
run when that pipeline is explicitly enabled — in the default angle-only mode they
are noise, since the niche no longer trades markets.

Called from the generic audit sampler via ``MLBNiche.audit_heuristics``; the audit
package never imports this module.
"""

from __future__ import annotations

import json
import logging
import time

from audit.suggestion import Suggestion
from config import cfg_get
from niches.mlb.discovery_audit import discovery_audit_findings
from niches.mlb.labels import PLAYER_PROP_TYPES

log = logging.getLogger(__name__)

_MODULE = "niches/mlb/validation.py"
_ANGLE_MODULE = "niches/mlb/thesis.py"


def mlb_audit_heuristics(memory, ledger, config=None) -> list[Suggestion]:
    """Return MLB-specific audit findings. Angle-quality first; the legacy Kalshi-
    prediction checks only when that pipeline is on. Best-effort; never raises."""
    findings: list[Suggestion] = []
    repo = getattr(memory, "mlb_thesis", None) if memory else None
    if repo is not None:
        try:
            settled = repo.settled_sample(limit=400)
        except Exception:  # noqa: BLE001
            settled = []
        try:
            recent = repo.recent_angles(limit=400)
        except Exception:  # noqa: BLE001
            recent = []
        try:
            roi_rows = repo.type_roi(min_bets=1)
        except Exception:  # noqa: BLE001
            roi_rows = []
        findings += _angle_calibration(settled)
        findings += _unprofitable_angle_types(roi_rows)
        findings += _angles_on_thin_data(recent)
        findings += _angles_unresolved_player(recent)

    # The Kalshi-prediction pipeline is off by default; its prediction-ledger
    # checks (right market/player, quotes, AI refinement) are noise for an angle-
    # only niche. Run them only when that pipeline is explicitly enabled.
    if config is not None and cfg_get(config, "kalshi_pipeline_enabled", False):
        findings += _legacy_prediction_checks(memory, ledger)
    return findings


def _legacy_prediction_checks(memory, ledger) -> list[Suggestion]:
    """The original Kalshi-prediction integrity checks — only relevant when the
    trading pipeline is on."""
    findings: list[Suggestion] = []
    since = time.time() - 7 * 86400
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


# ----------------------------------------------------------- angle quality
def _evidence(row: dict) -> dict:
    raw = row.get("evidence_json")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _angle_calibration(settled: list[dict]) -> list[Suggestion]:
    """Per prop type, compare the model's average probability of the event to how
    often the event actually happened. A large persistent gap means the angles are
    systematically over- or under-confident — the single most useful signal for
    'are the predictions any good'. Needs a real sample before it speaks."""
    by_type: dict[str, list[tuple[float, int]]] = {}
    for r in settled:
        mp = r.get("model_prob")
        outcome = r.get("outcome")
        if mp is None or outcome is None:
            continue
        # model_prob is P(event); a YES lean wins when the event happens, a NO
        # lean when it doesn't — so recover whether the EVENT occurred.
        event = int(outcome) if str(r.get("side")).upper() == "YES" \
            else 1 - int(outcome)
        by_type.setdefault(r.get("market_type") or "?", []).append(
            (float(mp), event))
    out: list[Suggestion] = []
    for mtype, rows in by_type.items():
        if len(rows) < 20:
            continue
        pred = sum(p for p, _ in rows) / len(rows)
        real = sum(e for _, e in rows) / len(rows)
        gap = pred - real
        if abs(gap) < 0.15:
            continue
        lean = "over-confident" if gap > 0 else "under-confident"
        out.append(Suggestion.create(
            category="architecture", severity=3,
            title=f"MLB {mtype} angles are {lean}",
            description=(
                f"Over {len(rows)} settled {mtype} angles the model predicted the "
                f"event at {pred:.0%} on average but it happened {real:.0%} of the "
                f"time (gap {gap:+.0%}). The angles for this prop are "
                f"systematically {lean}; recalibrate the model or its baseline."),
            evidence_summary=(f"{mtype}: predicted {pred:.0%} vs actual {real:.0%} "
                              f"over {len(rows)} settled angles"),
            suggested_action=(
                "Fit a per-type probability correction from settled angles "
                "(thesis_calibration) or revisit the model's rate inputs."),
            affected_niche="mlb", affected_module=_ANGLE_MODULE))
    return out


def _unprofitable_angle_types(roi_rows: list[dict]) -> list[Suggestion]:
    """A (type, side) angle bucket that LOSES money over a real priced sample. This
    is the honest 'wrong-way' signal: raw win rate is meaningless for asymmetric
    props (a 16% home-run longshot bought cheap is fine), so a bucket is only
    flagged when its realized ROI is clearly negative — it's actually bleeding
    money, not just hitting rarely."""
    bad = [r for r in roi_rows
           if (r.get("bets") or 0) >= 30 and (r.get("roi") if r.get("roi")
                                              is not None else 0.0) < -0.10]
    if not bad:
        return []
    worst = ", ".join(f"{r['market_type']}/{r['side']} ROI {r['roi']:+.0%} "
                      f"({r['bets']} bets, {r['win_rate']:.0%} win)"
                      for r in bad[:5])
    return [Suggestion.create(
        category="architecture", severity=3,
        title="MLB angle type(s) losing money over a real sample",
        description=(
            f"{len(bad)} angle bucket(s) settled with negative ROI (under -10% per "
            f"unit) over 30+ priced bets: {worst}. These leans are genuinely "
            "unprofitable at the prices offered — not just low-hit-rate longshots — "
            "so the model/baseline or the edge bar for them should be revisited."),
        evidence_summary=worst,
        suggested_action=(
            "Revisit the baseline/min_edge for these prop types in thesis.py or "
            "the model's rate inputs; the ROI tilt dampens but never fixes a "
            "fundamentally -EV lean."),
        affected_niche="mlb", affected_module=_ANGLE_MODULE)]


def _angles_on_thin_data(recent: list[dict]) -> list[Suggestion]:
    """Angles delivered on thin enrichment — the lean still ships, but on season
    rate alone it is a weaker baseball read than the system is capable of."""
    thin = [r for r in recent
            if any(str(f).startswith("thin_enrichment")
                   for f in (_evidence(r).get("validation_flags") or []))]
    if len(thin) < 10:
        return []
    return [Suggestion.create(
        category="data_source", severity=2,
        title="MLB angles built on thin enrichment",
        description=(
            f"{len(thin)} recent angles were priced with one or more enrichment "
            "layers absent (lineup PA, platoon, rolling form, Statcast, umpire). "
            "They still ship, but on weaker data — and confidence has less signal "
            "to separate strong from marginal leans. Check lineup post timing and "
            "the pybaseball/Statcast feeds at angle-build time (~1h pregame)."),
        evidence_summary=f"{len(thin)} angles flagged thin_enrichment",
        suggested_action=(
            "Verify enrichment runs in the angle path (_enrich_angle_meta) and "
            "that pybaseball/lineup feeds are warm by the delivery window."),
        affected_niche="mlb", affected_module="niches/mlb/prop_enrichment.py")]


def _angles_unresolved_player(recent: list[dict]) -> list[Suggestion]:
    """Angles whose subject never resolved to an MLB player id — lineup, rolling
    form, and Statcast can't run for them, so the angle is season-rate-only."""
    bad = [r for r in recent
           if not (r.get("player_id") or _evidence(r).get("subject_player_id"))]
    if len(bad) < 10:
        return []
    return [Suggestion.create(
        category="data_source", severity=3,
        title="MLB angles made without a resolved player id",
        description=(
            f"{len(bad)} recent angles have no resolved ``subject_player_id`` — "
            "name resolution failed, so lineup/rolling/Statcast enrichment was "
            "skipped and the angle leaned on season rate alone. Warm the "
            "mlb_players store or fix resolution in player_knowledge."),
        evidence_summary=f"{len(bad)} angles missing a resolved player id",
        suggested_action=(
            "Audit MLBPlayerKnowledge.resolve_id coverage and the mlb_players "
            "store; consider a name-normalization pass for the misses."),
        affected_niche="mlb",
        affected_module="niches/mlb/player_knowledge.py")]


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
