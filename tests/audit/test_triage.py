"""Triage: dedupe by suggestion_id, resurface counting, severity clamping."""

from __future__ import annotations

from audit.suggestion import Suggestion, make_suggestion_id
from audit.triage import triage_suggestions


def _payload(title="Fix the resolver", severity=4, category="code",
             module="niches/chess/player_resolver.py", markets=None):
    return {"category": category, "severity": severity, "title": title,
            "description": "desc", "affected_module": module,
            "suggested_action": "do x", "evidence_markets": markets or ["M1"]}


def test_duplicate_payloads_merge_to_one(mem):
    a = _payload(markets=["M1", "M2"])
    b = _payload(markets=["M2", "M3"])   # same id, different evidence
    out = triage_suggestions([a, b], mem)
    assert len(out) == 1
    # Evidence is unioned across the duplicates.
    assert set(out[0].evidence_markets) == {"M1", "M2", "M3"}


def test_severity_is_clamped_1_to_5():
    out = triage_suggestions([_payload(severity=99), _payload(
        title="other", severity=-3)], None)
    by_title = {s.title: s for s in out}
    assert by_title["Fix the resolver"].severity == 5
    assert by_title["other"].severity == 1


def test_bad_category_defaults_to_code():
    out = triage_suggestions([_payload(category="nonsense")], None)
    assert out[0].category == "code"


def test_resurface_increments_and_preserves_first_seen(mem):
    first = triage_suggestions([_payload()], mem)
    assert first[0].times_resurfaced == 0
    mem.upsert_suggestion(first[0])
    first_seen = first[0].first_seen_at

    second = triage_suggestions([_payload()], mem)
    assert second[0].suggestion_id == first[0].suggestion_id
    assert second[0].times_resurfaced == 1
    assert second[0].first_seen_at == first_seen


def test_resurface_preserves_human_status(mem):
    out = triage_suggestions([_payload()], mem)
    mem.upsert_suggestion(out[0])
    mem.mark_suggestion_status(out[0].suggestion_id, "dismissed", note="nope")

    again = triage_suggestions([_payload()], mem)
    # Re-finding a dismissed suggestion must not reset it to open.
    assert again[0].status == "dismissed"


def test_stable_id_matches_helper():
    s = Suggestion.create("code", 3, "Fix The Thing",
                          "d", affected_module="x.py")
    assert s.suggestion_id == make_suggestion_id("code", "x.py", "Fix The Thing")
    # Whitespace/case differences normalize to the same id.
    assert (make_suggestion_id("code", "x.py", "fix   the thing")
            == s.suggestion_id)
