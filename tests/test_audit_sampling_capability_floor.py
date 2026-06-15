"""Auditor sampling hygiene (Sprint 12 §D): each niche's audit sample is bounded
below by the timestamp of its most recent capability, and the H5 keyword
heuristic is suppressed for a niche that just registered a capability."""

from __future__ import annotations

import calendar
import time

from audit.sampler import find_heuristic_suggestions, select_audit_sample
from store.market_memory import MarketMemory


class _FakeLedger:
    """Records the ``since`` each query was issued with; returns fixed rows."""

    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls: list[tuple] = []

    def recent_predictions_with_ai(self, niche, since=0.0, limit=500):
        self.calls.append((niche, since))
        return list(self.rows)


def _cap_epoch(iso: str) -> float:
    return float(calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")))


def test_sample_floor_uses_most_recent_capability(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    m.mark_capability_added("chess_player_resolver_v3", "chess")
    cap = m.get_most_recent_capability("chess")
    cap_epoch = _cap_epoch(cap["registered_at"])

    led = _FakeLedger()
    select_audit_sample(m, led, ["chess"], respect_capabilities=True)
    chess_calls = [s for (n, s) in led.calls if n == "chess"]
    assert chess_calls
    # The ledger feed was bounded at the capability timestamp, not now-1h.
    assert abs(chess_calls[0] - cap_epoch) < 3
    m.close()


def test_sample_floor_defaults_to_lookback_without_capability(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    led = _FakeLedger()
    before = time.time()
    select_audit_sample(m, led, ["cs2"], lookback_hours=1,
                        respect_capabilities=True)
    since = [s for (n, s) in led.calls if n == "cs2"][0]
    assert before - 3700 <= since <= before - 3500  # ~ now - 1h
    m.close()


def test_respect_flag_off_ignores_capability(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    m.mark_capability_added("x", "chess")
    led = _FakeLedger()
    before = time.time()
    select_audit_sample(m, led, ["chess"], lookback_hours=1,
                        respect_capabilities=False)
    since = [s for (n, s) in led.calls if n == "chess"][0]
    assert before - 3700 <= since <= before - 3500  # default window, ignores cap
    m.close()


def _keyword_rows(niche, n):
    now = time.time()
    return [{"niche": niche, "market_id": f"{niche.upper()}-{i}",
             "ai_rationale": "resolved the wrong chess.com handle (stub account)",
             "created_at": now} for i in range(n)]


def test_h5_fires_without_a_recent_capability(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    led = _FakeLedger(rows=_keyword_rows("chess", 5))
    found = find_heuristic_suggestions(m, led, phantom_suppression_hours=4)
    titles = [s.title for s in found]
    assert any("flagging upstream bug across chess" in t for t in titles)
    m.close()


def test_h5_suppressed_after_recent_capability(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    m.mark_capability_added("chess_player_resolver_v3", "chess")
    led = _FakeLedger(rows=_keyword_rows("chess", 5))
    found = find_heuristic_suggestions(m, led, phantom_suppression_hours=4)
    titles = [s.title for s in found]
    assert not any("flagging upstream bug across chess" in t for t in titles)
    m.close()


def test_h5_not_suppressed_when_capability_is_old(tmp_path):
    m = MarketMemory(str(tmp_path / "m.sqlite"))
    m.mark_capability_added("chess_player_resolver_v3", "chess")
    # Backdate the capability well beyond the suppression window.
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 10 * 3600))
    m._execute("UPDATE capabilities SET added_at=? WHERE niche='chess'", (old,))
    led = _FakeLedger(rows=_keyword_rows("chess", 5))
    found = find_heuristic_suggestions(m, led, phantom_suppression_hours=4)
    titles = [s.title for s in found]
    assert any("flagging upstream bug across chess" in t for t in titles)
    m.close()
