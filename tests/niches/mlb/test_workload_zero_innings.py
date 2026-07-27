"""A 0.0-inning start is the most informative outing in a pitcher's sample,
and the workload projection used to throw it away.

``s.get("ip") or 99`` turned a pitcher pulled before recording an out into a
99-inning start, so the worst possible outing was invisible to opener
detection — and the line above it dropped that start from the average
entirely. Net effect: a pitcher who got shelled projected BETTER than he
really was. CLAUDE.md RULE 1 corollary 4 — 0 and None are different.
"""

from niches.mlb.workload import _project_ip, _recent_ip_avg


def _starts(*ips):
    """Recent starts, oldest first — the order ``_project_ip`` expects."""
    return [{"ip": ip} for ip in ips]


def test_a_zero_inning_disaster_drags_the_projection_down():
    """The bug in one assertion: the pitcher who got pulled before an out must
    project LOWER than the one who didn't."""
    shelled, _ = _project_ip(_starts(6.0, 6.0, 0.0))
    steady, _ = _project_ip(_starts(6.0, 6.0, 6.0))
    assert shelled < steady


def test_a_zero_inning_start_counts_toward_opener_detection():
    """Two short outings in the last three is the opener pattern — and 0.0 is
    as short as it gets. It used to read as 99 innings and not count."""
    _, opener = _project_ip(_starts(6.0, 0.0, 1.0))
    assert opener is True


def test_a_zero_inning_start_is_in_the_average_and_missing_ones_are_not():
    # Three starts, one of them a 0.0: the mean is over all three.
    assert _recent_ip_avg(_starts(6.0, 3.0, 0.0)) == 3.0
    # A start whose innings the feed never carried is EXCLUDED from both the
    # numerator and the denominator — not counted as a zero.
    assert _recent_ip_avg([{"ip": 6.0}, {"ip": None}, {}]) == 6.0
    assert _recent_ip_avg([]) is None
    assert _recent_ip_avg([{"ip": None}]) is None


def test_no_usable_starts_projects_nothing_rather_than_a_league_default():
    """There used to be a flat 5.3 here, asserting a league-typical outing for
    a pitcher we had never seen throw."""
    for starts in ([], None, [{"ip": None}], [{"ip": "n/a"}]):
        assert _project_ip(starts) == (None, False)


def test_a_real_workload_still_projects_and_stays_in_sane_bounds():
    proj, opener = _project_ip(_starts(6.0, 6.0, 6.0))
    assert proj == 6.0 and opener is False
    # Clamped at both ends however extreme the log.
    assert _project_ip(_starts(9.0, 9.0, 9.0))[0] == 7.5
    assert _project_ip(_starts(1.0, 1.0, 1.0))[0] == 3.5
