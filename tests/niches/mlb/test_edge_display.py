"""Edge-vs-market display math (#6)."""

import pytest

from niches.mlb.edge_display import (compute_edge, edge_from_prices,
                                     implied_from_prices)


def test_implied_from_midpoint():
    assert implied_from_prices(40, 44) == pytest.approx(0.42)


def test_implied_single_side():
    assert implied_from_prices(None, 44) == pytest.approx(0.44)
    assert implied_from_prices(40, None) == pytest.approx(0.40)


def test_implied_none_without_prices():
    assert implied_from_prices(None, None) is None
    assert implied_from_prices(0, 100) is None  # untradeable extremes


def test_compute_edge_yes_side():
    edge = compute_edge(0.55, 0.42, "YES")
    assert edge["net_edge"] == pytest.approx(0.13)
    assert edge["edge_bps"] == 1300
    assert edge["side"] == "YES"


def test_compute_edge_no_side():
    # Model 0.30 YES, market implied 0.42 YES → NO has a 0.12 edge.
    edge = compute_edge(0.30, 0.42, "NO")
    assert edge["net_edge"] == pytest.approx(0.12)
    assert edge["side"] == "NO"


def test_compute_edge_missing_inputs():
    assert compute_edge(None, 0.42, "YES") == {}
    assert compute_edge(0.5, None, "YES") == {}


def test_edge_from_prices_end_to_end():
    edge = edge_from_prices(0.60, "YES", 40, 44)
    assert edge["implied_prob"] == pytest.approx(0.42)
    assert edge["net_edge"] == pytest.approx(0.18)
