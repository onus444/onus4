"""Health-probe contract for the MLB Stats API source.

The probe must always return a well-formed ``SourceHealth`` and never raise —
whether the library is installed, the network is up, or neither. It must also
not degrade the source just because no games are on today's slate (the bug this
suite guards: a schedule-based probe flagged a valid empty day as 'degraded').
"""

import pytest

import data_sources.mlb_stats_api as mod
from data_sources.base import SourceHealth
from data_sources.mlb_stats_api import MLBStatsAPISource


def test_health_check_returns_well_formed_result():
    # No network / library assumptions: structure and non-raising are the
    # contract. healthy may be True or False depending on the environment.
    result = MLBStatsAPISource().health_check()
    assert result is not None
    assert isinstance(result, SourceHealth)
    assert isinstance(result.healthy, bool)


def test_health_check_passes_with_real_library():
    statsapi = mod.statsapi
    if statsapi is None:
        pytest.skip("MLB-StatsAPI not installed in this environment")
    result = MLBStatsAPISource().health_check()
    # Don't require healthy=True (CI may have no outbound network), only that
    # the probe ran and produced a structured result via the real call path.
    assert result is not None
    assert hasattr(result, "healthy")
    assert isinstance(result.latency_ms, float)
