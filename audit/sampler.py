"""Audit sampling + cheap deterministic heuristics.

Two responsibilities, both feeding the AuditorAI:

1. ``select_audit_sample`` — pick the *interesting* predictions for this cycle
   (auditing some to improve all) plus a small random control set, so the
   expensive LLM pass looks at signal, not the firehose.
2. ``find_heuristic_suggestions`` — deterministic patterns (H1-H5) that don't
   need an LLM at all. They give the auditor a head start and catch issues the
   LLM might miss; the LLM then augments, dedupes, and contextualizes them.

Reads ``store/`` (memory + ledger) only — no niche code, no LLM. Niche-agnostic:
a third niche is sampled and heuristic-checked with zero changes here.
"""

from __future__ import annotations

import calendar
import json
import logging
import random
import time

from audit.suggestion import Suggestion

log = logging.getLogger(__name__)


def _iso_to_epoch(iso) -> float | None:
    """Epoch of an ISO ``%Y-%m-%dT%H:%M:%SZ`` (UTC) timestamp, or None."""
    if not iso:
        return None
    try:
        return float(calendar.timegm(
            time.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, TypeError):
        return None


def _niche_sample_floor(memory, niche: str, default_since: float,
                        respect_capabilities: bool) -> float:
    """Lower bound (epoch) on the predictions sampled for a niche. With
    ``respect_capabilities`` on, it's the timestamp of the niche's most recent
    capability marker — so predictions generated BEFORE a recent fix (no longer
    representative of the current system) are excluded. Falls back to the default
    lookback window when the niche has no capability on record. Reads the store
    only (never niche code) — niche-agnostic."""
    if not respect_capabilities:
        return default_since
    try:
        cap = memory.get_most_recent_capability(niche)
    except Exception:  # noqa: BLE001 — a floor lookup must not crash sampling
        cap = None
    if not cap:
        return default_since
    epoch = _iso_to_epoch(cap.get("registered_at"))
    return epoch if epoch is not None else default_since

# The AI "raising its hand" about an upstream bug in its own reasoning text.
DIAGNOSTIC_KEYWORDS = (
    "wrong", "misresolved", "mis-resolved", "wrong account", "wrong handle",
    "placeholder", "stub", "provisional", "broken", "incorrect account",
    "wrong chess.com", "stale", "bug",
)

# The audit categories a prediction can be flagged under (see module docstring
# in the sprint brief). CONTROL is the random catch-all.
AUDIT_CATEGORIES = (
    "HIGH_CONFIDENCE", "LOW_CONFIDENCE_AI_OVERRIDE", "QUANT_NEAR_FLOOR",
    "AI_FLAGGED_QUANT_BUG", "NEW_SUBJECT", "DATA_WISHLIST_HEAVY",
)


def _features_of(candidate: dict) -> dict:
    """The prediction's stored features (authoritative for subject/market_type).
    Tolerant of a missing or malformed ``features_json``."""
    raw = candidate.get("features_json")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return {}


def _subject_of(metadata: dict) -> str:
    for key in ("subject_team", "player_a", "team_a", "subject_a", "subject"):
        v = (metadata or {}).get(key)
        if v:
            return str(v)
    return ""


def _market_type_of(metadata: dict) -> str:
    return str((metadata or {}).get("market_type")
               or (metadata or {}).get("match_type") or "unknown")


def _has_keyword(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in DIAGNOSTIC_KEYWORDS)


def _classify(c: dict, *, new_subject: bool, wishlist_heavy: bool) -> list[str]:
    """The category tags a single (merged) candidate prediction earns."""
    tags: list[str] = []
    quant = c.get("quant_prob")
    final = c.get("final_prob")
    conf = c.get("confidence")
    ai_conf = c.get("ai_confidence")
    if conf is not None and conf > 0.5:
        tags.append("HIGH_CONFIDENCE")
    if (quant is not None and final is not None
            and abs(final - quant) > 0.05
            and (ai_conf is None or ai_conf < 0.4)):
        tags.append("LOW_CONFIDENCE_AI_OVERRIDE")
    if quant is not None and (quant < 0.01 or quant > 0.99):
        tags.append("QUANT_NEAR_FLOOR")
    if _has_keyword(c.get("ai_rationale")):
        tags.append("AI_FLAGGED_QUANT_BUG")
    if new_subject:
        tags.append("NEW_SUBJECT")
    if wishlist_heavy:
        tags.append("DATA_WISHLIST_HEAVY")
    return tags


def _merge_candidates(ledger_rows: list[dict], mem_rows: list[dict]) -> dict:
    """Merge the ledger feed (AI reasoning, confidence) with the memory feed
    (metadata, settled outcome) by market_id. Latest row per market wins (both
    feeds are newest-first)."""
    by_id: dict[str, dict] = {}
    for r in ledger_rows:
        mid = r.get("market_id")
        if not mid or mid in by_id:
            continue
        by_id[mid] = {
            "market_id": mid,
            "niche": r.get("niche"),
            "quant_prob": r.get("quant_prob"),
            "final_prob": r.get("final_prob"),
            "confidence": r.get("confidence"),
            "ai_confidence": r.get("ai_confidence"),
            "ai_rationale": r.get("ai_rationale") or "",
            "model_name": r.get("model_name"),
            "outcome_yes": r.get("outcome_yes"),
            "features_json": r.get("features_json"),
        }
    for r in mem_rows:
        mid = r.get("market_id")
        if not mid:
            continue
        d = by_id.setdefault(mid, {"market_id": mid, "niche": r.get("niche")})
        meta = r.get("metadata") or {}
        d.setdefault("quant_prob", r.get("model_prob"))
        if d.get("final_prob") is None:
            d["final_prob"] = r.get("ai_adjusted_prob")
        d["implied_prob"] = r.get("implied_prob")
        d["decision"] = r.get("decision")
        d["pass_reason"] = r.get("pass_reason")
        d["settled"] = bool(r.get("settled"))
        if d.get("outcome_yes") is None:
            d["outcome_yes"] = r.get("outcome_yes")
        d["title"] = r.get("title")
        d["subject"] = _subject_of(meta)
        d["market_type"] = _market_type_of(meta)

    # Subject + market_type come from the prediction's OWN features first (what
    # was actually predicted — authoritative), then fall back to the market
    # metadata. Without this, ledger-only candidates (well-formed predictions
    # that simply lack a matching recent memory row) surfaced to the auditor
    # with an empty subject and market_type='unknown', producing false
    # "unparsed prediction / integrity" suggestions on perfectly good rows.
    for d in by_id.values():
        feats = _features_of(d)
        feat_subject = _subject_of(feats)
        if feat_subject:
            d["subject"] = feat_subject
        elif not d.get("subject"):
            d["subject"] = ""
        feat_type = feats.get("market_type")
        if feat_type:
            d["market_type"] = feat_type
        elif not d.get("market_type"):
            d["market_type"] = "unknown"
    return by_id


def select_audit_sample(memory, ledger, niches: list[str],
                        per_niche_n: int = 5,
                        lookback_hours: int = 1,
                        rng: random.Random | None = None,
                        respect_capabilities: bool = True,
                        exclude_niches: set[str] | None = None) -> list[dict]:
    """Choose interesting predictions for this audit cycle.

    For each niche, return up to ``per_niche_n`` predictions per heuristic
    category (HIGH_CONFIDENCE, LOW_CONFIDENCE_AI_OVERRIDE, QUANT_NEAR_FLOOR,
    AI_FLAGGED_QUANT_BUG, NEW_SUBJECT, DATA_WISHLIST_HEAVY) plus a small random
    CONTROL set. Predictions audited in the last 24h are deprioritized (kept only
    to fill a category that would otherwise be empty).

    Sprint 12 §D: each niche's sample is bounded below by the timestamp of the
    most recent capability registered for that niche (when
    ``respect_capabilities`` is on). This prevents the auditor from re-finding
    bugs that a recent capability update already fixed — predictions generated
    before the fix no longer represent the current system.

    ``exclude_niches`` are niches whose prediction ledger is dormant (their
    pipeline is off, so the rows are frozen and stale). They are skipped here so
    the LLM auditor never re-surfaces dead predictions; such a niche is judged
    only by its ``audit_heuristics`` instead."""
    rng = rng or random.Random()
    now = time.time()
    exclude_niches = exclude_niches or set()
    default_since = now - lookback_hours * 3600.0
    try:
        recently_audited = memory.recently_audited_market_ids(24.0)
    except Exception:  # noqa: BLE001 — sampling must never crash the cycle
        recently_audited = set()

    selected: dict[str, dict] = {}

    for niche in niches:
        if niche in exclude_niches:
            continue
        since = _niche_sample_floor(memory, niche, default_since,
                                    respect_capabilities)
        # Translate the (possibly capability-bounded) floor back into the
        # lookback_hours the memory-side feed expects.
        niche_lookback_hours = max(0.0, (now - since) / 3600.0)
        try:
            ledger_rows = ledger.recent_predictions_with_ai(
                niche, since=since, limit=500)
        except Exception:  # noqa: BLE001
            ledger_rows = []
        try:
            mem_rows = memory.get_recent_predictions(
                niche, lookback_hours=niche_lookback_hours, limit=500)
        except Exception:  # noqa: BLE001
            mem_rows = []
        candidates = _merge_candidates(ledger_rows, mem_rows)
        if not candidates:
            continue

        # Per-market_type wishlist pressure for DATA_WISHLIST_HEAVY.
        wishlist_by_type = _wishlist_pressure(memory, niche)
        # Subjects with no settled calibration sample → NEW_SUBJECT.
        new_subject_flags = _new_subject_flags(memory, niche, candidates)

        # Bucket candidates by category.
        buckets: dict[str, list[dict]] = {cat: [] for cat in AUDIT_CATEGORIES}
        for mid, c in candidates.items():
            mt = c.get("market_type", "unknown")
            wishlist_heavy = wishlist_by_type.get(mt, 0) >= 3
            new_subject = new_subject_flags.get(mid, False)
            for tag in _classify(c, new_subject=new_subject,
                                 wishlist_heavy=wishlist_heavy):
                buckets[tag].append(c)

        for cat, items in buckets.items():
            # Prefer not-recently-audited; fall back to all if a category is
            # otherwise empty (we'd rather re-audit than miss a category).
            fresh = [c for c in items
                     if c["market_id"] not in recently_audited]
            pool = fresh or items
            rng.shuffle(pool)
            for c in pool[:per_niche_n]:
                _record(selected, c, cat)

        # CONTROL: a small random set so issues that trip no heuristic still get
        # eyes on them.
        control_pool = [c for mid, c in candidates.items()
                        if mid not in selected
                        and mid not in recently_audited]
        rng.shuffle(control_pool)
        for c in control_pool[:per_niche_n]:
            _record(selected, c, "CONTROL")

    # STARTUP_DECISIONS (Sprint 11 §E): decisions committed during the most
    # recent startup ritual deserve closer examination — they're the bot's
    # coherent best-guess view at session-start, not a rolling estimate.
    for c in _startup_decision_candidates(memory, ledger):
        if c.get("niche") in exclude_niches:
            continue
        _record(selected, c, "STARTUP_DECISIONS")

    return list(selected.values())


def _startup_decision_candidates(memory, ledger=None) -> list[dict]:
    """Candidate dicts for the markets the most recent startup ritual committed
    decisions on. The startup audit only records (market_id, niche, direction,
    probability), so each candidate is ENRICHED from the ledger's real
    prediction (subject + market_type from features, quant_prob, confidence, AI
    rationale) when available — otherwise an audited startup decision surfaces
    with subject='' and market_type='unknown' even though the full record
    exists. Niche-agnostic: reads the store only."""
    try:
        audit = memory.get_latest_startup_audit()
    except Exception:  # noqa: BLE001 — best-effort
        return []
    if not audit:
        return []
    made = (audit.get("step_4_decisions") or {}).get("decisions_made", []) or []
    out: list[dict] = []
    for d in made:
        mid = d.get("market_id")
        if not mid:
            continue
        cand = {"market_id": mid, "niche": d.get("niche"),
                "final_prob": d.get("probability"),
                "title": d.get("market_id")}
        _enrich_from_ledger(cand, ledger, mid)
        out.append(cand)
    return out


def _enrich_from_ledger(candidate: dict, ledger, market_id: str) -> None:
    """Fill a sparse candidate with the real prediction record (subject,
    market_type, quant_prob, confidence, AI rationale). Best-effort — a missing
    ledger row or lookup error leaves the candidate as-is."""
    if ledger is None or not hasattr(ledger, "audit_row_for_market"):
        return
    try:
        row = ledger.audit_row_for_market(market_id)
    except Exception:  # noqa: BLE001 — enrichment must never crash sampling
        row = None
    if not row:
        return
    feats = _features_of(row)
    subject = _subject_of(feats)
    if subject:
        candidate["subject"] = subject
    market_type = feats.get("market_type")
    if market_type:
        candidate["market_type"] = market_type
    candidate.setdefault("niche", row.get("niche"))
    candidate["quant_prob"] = row.get("quant_prob")
    if candidate.get("final_prob") is None:
        candidate["final_prob"] = row.get("final_prob")
    candidate["confidence"] = row.get("confidence")
    candidate["ai_confidence"] = row.get("ai_confidence")
    candidate["ai_rationale"] = row.get("ai_rationale") or ""


def _record(selected: dict, c: dict, category: str) -> None:
    mid = c["market_id"]
    rec = selected.get(mid)
    if rec is None:
        rec = {
            "market_id": mid,
            "niche": c.get("niche"),
            "audit_category": category,
            "audit_reasons": [category],
            "subject": c.get("subject", ""),
            "market_type": c.get("market_type", "unknown"),
            "quant_prob": c.get("quant_prob"),
            "final_prob": c.get("final_prob"),
            "confidence": c.get("confidence"),
            "ai_confidence": c.get("ai_confidence"),
            "implied_prob": c.get("implied_prob"),
            "decision": c.get("decision"),
            "pass_reason": c.get("pass_reason"),
            "ai_rationale": (c.get("ai_rationale") or "")[:600],
            "settled": c.get("settled"),
            "outcome_yes": c.get("outcome_yes"),
            "title": c.get("title"),
        }
        selected[mid] = rec
    elif category not in rec["audit_reasons"]:
        rec["audit_reasons"].append(category)


def _wishlist_pressure(memory, niche: str) -> dict:
    """market_type -> number of pending data-wishlist items, for the niche."""
    counts: dict[str, int] = {}
    try:
        pending = memory.get_pending_data_requests()
    except Exception:  # noqa: BLE001
        return counts
    for req in pending:
        if req.get("niche") and req.get("niche") != niche:
            continue
        mid = req.get("market_id")
        if not mid:
            continue
        try:
            market = memory.get_market(mid)
        except Exception:  # noqa: BLE001
            market = None
        mt = _market_type_of((market or {}).get("metadata", {}))
        counts[mt] = counts.get(mt, 0) + 1
    return counts


def _new_subject_flags(memory, niche: str, candidates: dict) -> dict:
    flags: dict[str, bool] = {}
    for mid, c in candidates.items():
        subject = c.get("subject", "")
        if not subject:
            flags[mid] = False
            continue
        try:
            hist = memory.get_subject_history(niche, subject, limit=1)
        except Exception:  # noqa: BLE001
            hist = []
        flags[mid] = not hist
    return flags


# ======================================================================
# Heuristic (LLM-free) suggestions — H1-H5
# ======================================================================
def find_heuristic_suggestions(memory, ledger,
                               phantom_suppression_hours: float = 4.0,
                               niche_registry=None,
                               exclude_niches: set[str] | None = None
                               ) -> list[Suggestion]:
    """Cheap, deterministic patterns that don't need an LLM call.

    ``exclude_niches`` are niches whose prediction ledger is dormant (pipeline
    off). Their rows are dropped from the cross-niche prediction feed the global
    heuristics (H1-H9) read, so stale predictions stop tripping them. The niche's
    own ``audit_heuristics`` hook still runs — that's its live audit surface."""
    findings: list[Suggestion] = []
    now = time.time()
    exclude_niches = exclude_niches or set()
    try:
        recent = ledger.recent_predictions_with_ai(
            None, since=now - 7 * 86400, limit=5000)
    except Exception:  # noqa: BLE001 — heuristics are best-effort
        recent = []
    if exclude_niches:
        recent = [r for r in recent if r.get("niche") not in exclude_niches]

    findings += _h1_model_cant_predict(recent, now)
    findings += _h2_ai_fighting_quant(recent)
    findings += _h3_never_resolving_subjects(memory)
    findings += _h4_unreliable_data_source(recent)
    findings += _h5_ai_raising_hand(recent, now, memory,
                                    phantom_suppression_hours)
    findings += _h6_decision_quality_drift(memory)
    findings += _h7_startup_portfolio_churn(memory)
    findings += _h8_stale_decisions(memory)
    findings += _h9_data_source_degradation(memory)
    findings += _niche_audit_findings(memory, ledger, niche_registry)
    # Capability floor for EVERY heuristic (not just H5): if a niche registered a
    # capability within the suppression window, a fresh fix likely addressed the
    # symptom — suppress that niche's findings until post-fix data accumulates,
    # so a just-applied fix isn't immediately re-flagged. Findings with no
    # affected_niche (system- or source-scoped) are never suppressed here.
    return _suppress_recently_fixed(findings, memory, now,
                                    phantom_suppression_hours)


def _niche_audit_findings(memory, ledger, niche_registry) -> list[Suggestion]:
    """Delegate to each niche's ``audit_heuristics`` hook (optional)."""
    if not niche_registry:
        return []
    out: list[Suggestion] = []
    for name, niche in niche_registry.items():
        fn = getattr(niche, "audit_heuristics", None)
        if not callable(fn):
            continue
        try:
            part = fn(memory, ledger) or []
            out.extend(part)
        except Exception:  # noqa: BLE001
            log.exception("audit: niche %s audit_heuristics failed", name)
    return out


def _suppress_recently_fixed(findings: list[Suggestion], memory, now: float,
                             hours: float) -> list[Suggestion]:
    """Drop findings whose ``affected_niche`` had a capability registered within
    ``hours`` — the phantom-suppression floor applied uniformly to all
    heuristics. Caches the per-niche check so each niche is looked up once."""
    decided: dict[str, bool] = {}
    kept: list[Suggestion] = []
    for s in findings:
        niche = getattr(s, "affected_niche", None)
        if not niche:
            kept.append(s)
            continue
        if niche not in decided:
            decided[niche] = _recently_capability_fixed(memory, niche, now, hours)
        if decided[niche]:
            log.info("auditor: suppressing heuristic finding %r — %s capability "
                     "registered within %.0fh (phantom suppression)",
                     s.title, niche, hours)
            continue
        kept.append(s)
    return kept


def _recently_capability_fixed(memory, niche: str, now: float,
                               hours: float) -> bool:
    """True when ``niche`` registered a capability within the last ``hours`` —
    the phantom-suppression signal (the symptom a heuristic flags may already be
    addressed by a fresh capability; suppress until post-fix predictions
    accumulate). Reads the store only; niche-agnostic."""
    if not niche or niche == "system" or memory is None:
        return False
    try:
        cap = memory.get_most_recent_capability(niche)
    except Exception:  # noqa: BLE001
        return False
    if not cap:
        return False
    epoch = _iso_to_epoch(cap.get("registered_at"))
    return epoch is not None and epoch >= now - hours * 3600.0


def _h1_model_cant_predict(recent: list[dict], now: float) -> list[Suggestion]:
    """A model with confidence < 0.10 on > 90% of recent predictions is
    admitting it can't predict — missing features or a wrong-shaped model."""
    day = [r for r in recent if (r.get("created_at") or 0) >= now - 86400]
    by_model: dict[str, list[dict]] = {}
    for r in day:
        m = r.get("model_name")
        if m:
            by_model.setdefault(m, []).append(r)
    out = []
    for model, rows in by_model.items():
        if len(rows) < 10:
            continue
        floored = sum(1 for r in rows
                      if (r.get("confidence") or 0) < 0.10)
        if floored / len(rows) > 0.90:
            niche = next((r.get("niche") for r in rows if r.get("niche")), None)
            out.append(Suggestion.create(
                category="architecture", severity=3,
                title=f"model {model} floors confidence on nearly every market",
                description=(
                    f"Model '{model}' reported confidence < 0.10 on "
                    f"{floored}/{len(rows)} recent predictions (>90%). The model "
                    "is effectively admitting it cannot predict this market "
                    "type: either required features are missing or the model is "
                    "wrong-shaped for the niche."),
                evidence_markets=[r.get("market_id") for r in rows[:5]],
                evidence_summary=(f"{floored}/{len(rows)} predictions by {model} "
                                  "in the last 24h had confidence < 0.10."),
                suggested_action=(
                    "Inspect the model's required_features vs what's actually "
                    "present at predict time; either wire the missing feed or "
                    "rethink the model's shape."),
                affected_niche=niche,
                affected_module=model))
    return out


def _h2_ai_fighting_quant(recent: list[dict]) -> list[Suggestion]:
    """An AI prompt used > 50 times with avg |final-quant| shift > 0.04 is
    consistently fighting the quant — structural error in the quant or prompt."""
    by_niche: dict[str, list[float]] = {}
    by_niche_ids: dict[str, list[str]] = {}
    for r in recent:
        q, f = r.get("quant_prob"), r.get("final_prob")
        n = r.get("niche")
        if q is None or f is None or not n:
            continue
        by_niche.setdefault(n, []).append(abs(f - q))
        by_niche_ids.setdefault(n, []).append(r.get("market_id"))
    out = []
    for niche, shifts in by_niche.items():
        if len(shifts) <= 50:
            continue
        avg = sum(shifts) / len(shifts)
        if avg > 0.04:
            out.append(Suggestion.create(
                category="prompt", severity=4,
                title=f"AI consistently fights the {niche} quant baseline",
                description=(
                    f"Across {len(shifts)} {niche} predictions the AI moved the "
                    f"quant probability by an average of {avg:.3f} (>0.04). When "
                    "the AI persistently overrides the quant, the quant (or the "
                    "researcher prompt) likely has a structural error."),
                evidence_markets=[m for m in by_niche_ids[niche][:5] if m],
                evidence_summary=(f"avg |final-quant| = {avg:.3f} over "
                                  f"{len(shifts)} {niche} predictions."),
                suggested_action=(
                    f"Review the {niche} quant model and "
                    f"niches/{niche}/niche.py researcher prompt for a systematic "
                    "bias the AI is correcting by hand."),
                affected_niche=niche,
                affected_module=f"niches/{niche}/niche.py"))
    return out


def _h3_never_resolving_subjects(memory) -> list[Suggestion]:
    """A subject predicted on > 5 times with no settled calibration sample —
    possibly wasting cycles on markets that never resolve cleanly."""
    out = []
    try:
        niches = memory.get_known_niches() if hasattr(memory, "get_known_niches") \
            else []
    except Exception:  # noqa: BLE001
        niches = []
    if not niches:
        # Fall back to scanning recent predictions across the usual niches.
        niches = ["chess", "cs2"]
    for niche in niches:
        try:
            preds = memory.get_recent_predictions(
                niche, lookback_hours=24 * 30, limit=2000)
        except Exception:  # noqa: BLE001
            continue
        by_subject: dict[str, list[str]] = {}
        for p in preds:
            subj = _subject_of(p.get("metadata") or {})
            if subj:
                by_subject.setdefault(subj, []).append(p.get("market_id"))
        for subject, mids in by_subject.items():
            if len(mids) <= 5:
                continue
            try:
                hist = memory.get_subject_history(niche, subject, limit=1)
            except Exception:  # noqa: BLE001
                hist = []
            if hist:
                continue
            out.append(Suggestion.create(
                category="config", severity=2,
                title=f"{niche} subject '{subject}' predicted often, never settles",
                description=(
                    f"'{subject}' has been predicted on {len(mids)} times in "
                    f"{niche} with zero settled outcomes on record. The bot may "
                    "be spending cycles on markets that never resolve cleanly "
                    "(or settlements aren't being captured)."),
                evidence_markets=[m for m in mids[:5] if m],
                evidence_summary=(f"{len(mids)} predictions on '{subject}', 0 "
                                  "settled calibration samples."),
                suggested_action=(
                    "Confirm these markets actually resolve and that the "
                    "settlement poller captures them; if they don't, deprioritize "
                    "the subject/market type."),
                affected_niche=niche))
    return out


def _h4_unreliable_data_source(recent: list[dict]) -> list[Suggestion]:
    """A niche where the prediction features come back empty in > 30% of
    predictions — the underlying data source is unreliable."""
    by_niche_total: dict[str, int] = {}
    by_niche_empty: dict[str, int] = {}
    by_niche_ids: dict[str, list[str]] = {}
    for r in recent:
        n = r.get("niche")
        if not n:
            continue
        by_niche_total[n] = by_niche_total.get(n, 0) + 1
        feats = (r.get("features_json") or "").strip()
        if feats in ("", "{}", "null"):
            by_niche_empty[n] = by_niche_empty.get(n, 0) + 1
            by_niche_ids.setdefault(n, []).append(r.get("market_id"))
    out = []
    for niche, total in by_niche_total.items():
        if total < 10:
            continue
        empty = by_niche_empty.get(niche, 0)
        rate = empty / total
        if rate > 0.30:
            out.append(Suggestion.create(
                category="data_source", severity=3,
                title=f"{niche} predictions frequently have no features",
                description=(
                    f"{empty}/{total} ({rate:.0%}) of recent {niche} predictions "
                    "carried empty feature sets — the data source feeding the "
                    "model is unreliable. Either fix the integration or downgrade "
                    "its weight in confidence scoring."),
                evidence_markets=[m for m in by_niche_ids.get(niche, [])[:5]
                                  if m],
                evidence_summary=(f"{rate:.0%} of {niche} predictions had empty "
                                  "features_json."),
                suggested_action=(
                    f"Audit the {niche} data-source integration for silent "
                    "fetch failures; add health-gating so an empty feed lowers "
                    "confidence instead of producing a blind prediction."),
                affected_niche=niche))
    return out


# Minimum settled decisions per market_type before a per-type Brier is trusted,
# and the Brier gap that makes a drift between types actionable.
_H6_MIN_PER_TYPE = 5
_H6_BRIER_GAP = 0.06


def _h6_decision_quality_drift(memory) -> list[Suggestion]:
    """Among recent SETTLED decisions in a niche, is the bot meaningfully worse
    on one market_type than another? If chess head_to_head decisions Brier 0.18
    but large_field decisions Brier 0.24, that's actionable — the model (or the
    AI's authority) is systematically miscalibrated on a whole market shape.

    Samples ``market_decisions`` directly via memory (Sprint 10 §4) — no
    niche-specific helper, so a third niche is covered with zero changes here."""
    out: list[Suggestion] = []
    try:
        niches = (memory.get_known_niches()
                  if hasattr(memory, "get_known_niches") else [])
    except Exception:  # noqa: BLE001
        niches = []
    if not niches:
        niches = ["chess", "cs2"]
    for niche in niches:
        try:
            decisions = memory.get_resolved_decisions(niche=niche, limit=1000)
        except Exception:  # noqa: BLE001 — heuristic is best-effort
            continue
        by_type: dict[str, list[float]] = {}
        ids_by_type: dict[str, list[str]] = {}
        for d in decisions:
            b = d.get("brier_contribution")
            if b is None:
                continue
            mt = d.get("market_type") or "unknown"
            by_type.setdefault(mt, []).append(float(b))
            ids_by_type.setdefault(mt, []).append(d.get("market_id"))
        stats = {mt: (sum(v) / len(v), len(v))
                 for mt, v in by_type.items() if len(v) >= _H6_MIN_PER_TYPE}
        if len(stats) < 2:
            continue
        worst_type, (worst_brier, worst_n) = max(stats.items(),
                                                 key=lambda kv: kv[1][0])
        best_type, (best_brier, _best_n) = min(stats.items(),
                                               key=lambda kv: kv[1][0])
        if worst_brier - best_brier < _H6_BRIER_GAP:
            continue
        out.append(Suggestion.create(
            category="model", severity=3,
            title=(f"{niche} decisions drift: {worst_type} much worse than "
                   f"{best_type}"),
            description=(
                f"Across settled decisions in {niche}, '{worst_type}' markets "
                f"show Brier {worst_brier:.3f} (n={worst_n}) while '{best_type}' "
                f"markets show {best_brier:.3f} — a gap of "
                f"{worst_brier - best_brier:.3f}. The bot is systematically less "
                f"calibrated on {worst_type} markets; the model or the AI's "
                "authority for that shape needs attention."),
            evidence_markets=[m for m in ids_by_type.get(worst_type, [])[:5] if m],
            evidence_summary=(f"{worst_type} brier {worst_brier:.3f} vs "
                              f"{best_type} brier {best_brier:.3f} ({niche})."),
            suggested_action=(
                f"Review the {niche} model and researcher-prompt authority for "
                f"{worst_type} markets; consider down-weighting confidence there "
                "until calibration catches up."),
            affected_niche=niche))
    return out


# H7: how many recent startup rituals to average churn over, and the rotation
# fraction that signals an unstable priority model / too-thin niche.
_H7_MIN_AUDITS = 2
_H7_CHURN_FRACTION = 0.50

# H8: a niche with more than this many followed markets whose standing decisions
# are older than this many days (unresolved, never refreshed) signals the refresh
# logic is too conservative.
_H8_STALE_DAYS = 7
_H8_MIN_STALE = 5


def _h7_startup_portfolio_churn(memory) -> list[Suggestion]:
    """If recent startup rituals have rotated >50% of the followed portfolio,
    the priority model is unstable or the niches lack enough good markets.
    Niche-agnostic: reads the startup_audits step-3 portfolio actions only."""
    try:
        audits = memory.get_startup_audits(limit=5)
    except Exception:  # noqa: BLE001 — heuristic is best-effort
        return []
    fractions: list[float] = []
    for a in audits:
        portfolio = a.get("step_3_portfolio") or {}
        kept = len(portfolio.get("kept", []) or [])
        rotated = (len(portfolio.get("unfollowed", []) or [])
                   + len(portfolio.get("added", []) or []))
        total = kept + rotated
        if total <= 0:
            continue
        fractions.append(rotated / total)
    if len(fractions) < _H7_MIN_AUDITS:
        return []
    avg = sum(fractions) / len(fractions)
    if avg < _H7_CHURN_FRACTION:
        return []
    return [Suggestion.create(
        category="architecture", severity=3,
        title="startup rituals rotate most of the followed portfolio",
        description=(
            f"Across the last {len(fractions)} startup rituals, an average of "
            f"{avg:.0%} of the followed portfolio was rotated (dropped or newly "
            "added) each wake-up. That much churn suggests the priority model is "
            "unstable between runs, or the niches don't have enough consistently "
            "good markets to follow."),
        evidence_summary=(f"avg startup rotation fraction {avg:.0%} over "
                          f"{len(fractions)} rituals (>= {_H7_CHURN_FRACTION:.0%})."),
        suggested_action=(
            "Inspect discovery/market_prioritizer scoring stability and the "
            "per-niche max_predictions_per_cycle; if a niche genuinely lacks "
            "good markets, an honestly-empty followed list is fine."),
        affected_module="discovery/market_prioritizer.py")]


def _h8_stale_decisions(memory) -> list[Suggestion]:
    """A niche with >5 followed markets whose standing decisions are >7 days old
    (unresolved, never refreshed) signals the refresh logic is too conservative.
    Niche-agnostic: iterates the niches memory has seen and reads decisions."""
    out: list[Suggestion] = []
    try:
        niches = (memory.get_known_niches()
                  if hasattr(memory, "get_known_niches") else [])
    except Exception:  # noqa: BLE001
        niches = []
    if not niches:
        niches = ["chess", "cs2"]
    cutoff = time.time() - _H8_STALE_DAYS * 86400.0
    for niche in niches:
        try:
            followed = memory.get_followed_markets(niche)
        except Exception:  # noqa: BLE001
            continue
        stale_ids: list[str] = []
        for row in followed:
            mid = row.get("market_id")
            if not mid:
                continue
            try:
                decision = memory.get_latest_decision(mid)
            except Exception:  # noqa: BLE001
                decision = None
            if not decision or decision.get("resolved_at"):
                continue
            age = _decision_epoch(decision.get("decided_at"))
            if age is not None and age < cutoff:
                stale_ids.append(mid)
        if len(stale_ids) <= _H8_MIN_STALE:
            continue
        out.append(Suggestion.create(
            category="config", severity=2,
            title=f"{niche} has stale standing decisions never refreshed",
            description=(
                f"{len(stale_ids)} followed {niche} markets carry an unresolved "
                f"standing decision older than {_H8_STALE_DAYS} days that has "
                "never been refreshed. Either the markets aren't resolving, or "
                "the decision-refresh cadence is too conservative to keep the "
                "bot's committed calls current as new information arrives."),
            evidence_markets=stale_ids[:5],
            evidence_summary=(f"{len(stale_ids)} {niche} standing decisions older "
                              f"than {_H8_STALE_DAYS}d, unrefreshed."),
            suggested_action=(
                "Review engine/decision_maker refresh triggers (refresh delta / "
                "steady-state hours) and confirm these markets actually resolve."),
            affected_niche=niche,
            affected_module="engine/decision_maker.py"))
    return out


def _decision_epoch(decided_at) -> float | None:
    """Epoch of an ISO ``%Y-%m-%dT%H:%M:%SZ`` decision timestamp, or None."""
    if not decided_at:
        return None
    try:
        epoch = time.mktime(time.strptime(str(decided_at), "%Y-%m-%dT%H:%M:%SZ"))
        return epoch - time.timezone
    except (ValueError, TypeError):
        return None


def _h5_ai_raising_hand(recent: list[dict], now: float, memory=None,
                        phantom_suppression_hours: float = 4.0
                        ) -> list[Suggestion]:
    """The AI's reasoning text mentions diagnostic keywords in > 3 predictions
    in the last hour — it's raising its hand about an upstream bug.

    Sprint 12 §D: if the niche registered a capability addressing this category
    within ``phantom_suppression_hours``, suppress the finding until enough
    fresh (post-capability) predictions accumulate — otherwise the keyword
    pile-up from before the fix keeps re-surfacing a phantom finding."""
    hour = [r for r in recent if (r.get("created_at") or 0) >= now - 3600]
    by_niche: dict[str, list[str]] = {}
    for r in hour:
        if _has_keyword(r.get("ai_rationale")):
            by_niche.setdefault(r.get("niche") or "system", []).append(
                r.get("market_id"))
    out = []
    for niche, mids in by_niche.items():
        if len(mids) <= 3:
            continue
        if _recently_capability_fixed(memory, niche, now,
                                      phantom_suppression_hours):
            log.info("auditor H5: suppressing '%s' — capability registered "
                     "within %.0fh (phantom suppression)", niche,
                     phantom_suppression_hours)
            continue
        out.append(Suggestion.create(
            category="code", severity=4,
            title=f"AI flagging upstream bug across {niche} predictions",
            description=(
                f"In the last hour the AI used diagnostic language "
                f"(wrong/misresolved/stub/provisional/...) in {len(mids)} "
                f"{niche} predictions. That concentration almost always points "
                "at a single upstream bug the AI keeps working around."),
            evidence_markets=[m for m in mids[:5] if m],
            evidence_summary=(f"{len(mids)} {niche} AI rationales in the last "
                              "hour contained diagnostic keywords."),
            suggested_action=(
                "Read the cited rationales; they usually name the broken "
                "component (e.g. a misresolved player handle). Fix it upstream "
                "rather than per-prediction."),
            affected_niche=(niche if niche != "system" else None)))
    return out


# H9: minimum consults of a source before its empty-rate is trusted, and the
# empty/unavailable fraction that makes a source's degradation actionable.
_H9_MIN_SAMPLES = 8
_H9_EMPTY_RATE = 0.50
# Reasons that indicate the SOURCE failed (vs. legitimate states like
# season_no_data_yet / entity_not_found / disabled, which are not source faults).
_H9_FAILURE_REASONS = ("source_unavailable", "source_returned_empty",
                       "rate_limited", "parse_error", "schema_mismatch")


def _h9_data_source_degradation(memory) -> list[Suggestion]:
    """Across recent decisions, quantify how often each data source's canonical
    provenance reported a FAILURE (down / empty payload / rate-limited / parse
    error). A source failing on > 50% of its consults over the last 24h is
    degrading every prediction that depends on it — surfaced so the operator
    fixes the FEED, not the model. Niche-agnostic: reads only the canonical
    ``data_sources_consulted`` provenance on ``market_decisions`` (Sprint 15)."""
    try:
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                               time.gmtime(time.time() - 86400))
        decisions = memory.get_recent_decisions(since_iso=cutoff, limit=5000)
    except Exception:  # noqa: BLE001 — heuristic is best-effort
        return []

    total: dict[str, int] = {}
    failed: dict[str, int] = {}
    ids: dict[str, list[str]] = {}
    reasons: dict[str, dict[str, int]] = {}
    for d in decisions:
        for meta in (d.get("data_sources_consulted") or []):
            if not isinstance(meta, dict):
                continue
            src = meta.get("source") or "unknown"
            total[src] = total.get(src, 0) + 1
            if meta.get("is_empty") and \
                    meta.get("empty_reason") in _H9_FAILURE_REASONS:
                failed[src] = failed.get(src, 0) + 1
                ids.setdefault(src, []).append(d.get("market_id"))
                rc = reasons.setdefault(src, {})
                reason = str(meta.get("empty_reason"))
                rc[reason] = rc.get(reason, 0) + 1

    out: list[Suggestion] = []
    for src, n in total.items():
        if n < _H9_MIN_SAMPLES:
            continue
        bad = failed.get(src, 0)
        rate = bad / n
        if rate <= _H9_EMPTY_RATE:
            continue
        breakdown = ", ".join(
            f"{k}×{v}" for k, v in
            sorted(reasons.get(src, {}).items(), key=lambda kv: -kv[1])) or "n/a"
        out.append(Suggestion.create(
            category="data_source", severity=3,
            title=f"data source {src} is degrading ({rate:.0%} failed consults)",
            description=(
                f"Over the last 24h the {src} source returned a failure on "
                f"{bad}/{n} ({rate:.0%}) of the times a model consulted it "
                f"(reasons: {breakdown}). This is a SOURCE problem, not a model "
                "one — predictions depending on it are running blind or "
                "abstaining. Legitimate empty states (season not started, entity "
                "not found, disabled) are excluded from this count."),
            evidence_markets=[m for m in ids.get(src, [])[:5] if m],
            evidence_summary=(f"{src}: {bad}/{n} consults failed in 24h "
                              f"({breakdown})."),
            suggested_action=(
                f"Investigate the {src} integration (auth/quota/endpoint shape) "
                "and its normalizer; add or check health-gating so an unhealthy "
                "feed lowers confidence rather than silently emptying."),
            affected_module=f"data_sources/{src}.py"))
    return out
