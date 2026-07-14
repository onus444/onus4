"""props_core.firm_deadline — the firm-or-drop partition. Before the deadline
everything publishes; at/after it only firmed (calibrated) angles survive."""

from props_core.firm_deadline import DROP_UNFIRMED, firm_or_drop


def _firm(pid):
    return {"player": pid, "calibrated_prob": 0.61}


def _early(pid):
    return {"player": pid, "model_prob": 0.58}   # no calibrated_prob


def test_before_deadline_keeps_everything():
    cards = [_firm("A"), _early("B")]
    keep, drop = firm_or_drop(cards, deadline_passed=False)
    assert keep == cards and drop == []


def test_at_deadline_drops_unfirmed_only():
    firm, early = _firm("A"), _early("B")
    keep, drop = firm_or_drop([firm, early], deadline_passed=True)
    assert keep == [firm]           # priced angle survives
    assert drop == [early]          # un-priced early read is withheld


def test_order_is_preserved():
    cards = [_firm("A"), _early("B"), _firm("C"), _early("D")]
    keep, drop = firm_or_drop(cards, deadline_passed=True)
    assert [c["player"] for c in keep] == ["A", "C"]
    assert [c["player"] for c in drop] == ["B", "D"]


def test_empty_input():
    assert firm_or_drop([], deadline_passed=True) == ([], [])
    assert firm_or_drop(None, deadline_passed=False) == ([], [])


def test_drop_reason_is_exported_for_the_invalidate_path():
    assert "market line" in DROP_UNFIRMED
