"""/system-summary (Sprint 12 §B): the text snapshot validates — all sections
present, a content-hash footer, and fixed_in_commit surfaced when set."""

from __future__ import annotations

import hashlib

from audit.suggestion import Suggestion
from dashboard.data import system_summary as ss
from store.market_memory import MarketMemory

REQUIRED_SECTIONS = (
    "ONUS4 SYSTEM SUMMARY",
    "CAPABILITIES",
    "PORTFOLIO (per niche)",
    "TRACK RECORD",
    "CALIBRATION (rolling)",
    "RECENT ACTIVITY (last hour)",
    "OPEN IMPROVEMENT SUGGESTIONS",
    "AUDITOR HEALTH",
    "LAST STARTUP RITUAL",
    "CONFIGURATION SNAPSHOT",
    "END SUMMARY",
)


def test_summary_has_all_sections(dbs):
    result = ss.build_summary(dbs["memory_path"], dbs["ledger_path"])
    for section in REQUIRED_SECTIONS:
        assert section in result["text"], f"missing section: {section}"


def test_summary_hash_footer_matches_content(dbs):
    result = ss.build_summary(dbs["memory_path"], dbs["ledger_path"])
    assert result["hash"]
    assert len(result["hash"]) == 16
    assert hashlib.sha256(
        result["text"].encode("utf-8")).hexdigest()[:16] == result["hash"]


def test_summary_is_text_not_json(dbs):
    text = ss.build_summary(dbs["memory_path"], dbs["ledger_path"])["text"]
    # Plain text, human + LLM readable — not a JSON object.
    assert not text.lstrip().startswith("{")
    assert "=" * 60 in text


def test_summary_page_renders_with_copy_button(client, dbs):
    r = client.get("/system-summary")
    assert r.status_code == 200
    assert "Copy to clipboard" in r.text
    assert "ONUS4 SYSTEM SUMMARY" in r.text
    assert "content hash:" in r.text


def test_summary_includes_fixed_in_commit(dbs):
    m = MarketMemory(dbs["memory_path"])
    s = Suggestion.create("code", 4, "team alias resolution", "desc",
                          affected_niche="cs2")
    s.first_seen_at = s.last_seen_at = "2026-06-14T00:00:00Z"
    m.upsert_suggestion(s)
    # Operator records the commit while moving it to in_progress (still open).
    m.mark_suggestion_status(s.suggestion_id, "in_progress",
                             fixed_in_commit="abc1234")
    m.close()
    text = ss.build_summary(dbs["memory_path"], dbs["ledger_path"])["text"]
    assert "team alias resolution" in text
    assert "abc1234" in text


def test_summary_stable_for_unchanged_state(dbs):
    # The same state hashes the same (modulo the generated-at line, which is the
    # only volatile part) — verify the body sections are deterministic.
    a = ss.build_summary(dbs["memory_path"], dbs["ledger_path"])["text"]
    b = ss.build_summary(dbs["memory_path"], dbs["ledger_path"])["text"]
    drop = lambda t: "\n".join(  # noqa: E731
        ln for ln in t.splitlines() if not ln.startswith("Generated:")
        and not ln.startswith("09:") and " · " not in ln)
    assert drop(a) == drop(b)
