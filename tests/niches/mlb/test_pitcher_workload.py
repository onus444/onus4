"""The pitcher workload read (IP-per-start) rejects a mixed relief/start
season: IP÷GS counts ALL innings but only STARTS, so a reliever-turned-starter
reads as a 7+ IP workhorse and his K/outs early reads go absurd (~97% overs).
A contaminated quotient reports no workload → the model's honest default."""

from niches.mlb.player_knowledge import MLBPlayerKnowledge


class _Api:
    def __init__(self, stats):
        self._stats = stats

    def get_pitcher_season_stats(self, pid, season=None):
        return self._stats


def _profile(stats):
    pk = MLBPlayerKnowledge(repo=None, mlb_api=_Api(stats))
    pk.resolve_id = lambda *a, **k: 77
    return pk.pitcher_strikeout_profile("Mason Montgomery", mlb_id=77)


def test_pure_starter_ip_per_start_is_trusted():
    k9, ip_per_start, _ = _profile({"K9": 9.1, "IP": 96.0,
                                    "games_started": 16, "games_pitched": 16})
    assert k9 == 9.1 and ip_per_start == 6.0


def test_reliever_turned_starter_reports_no_workload():
    # 30 IP across 24 appearances but only 4 starts: IP÷GS says 7.5 "per
    # start" — contaminated. The profile reports None, and nothing downstream
    # substitutes a number for it any more.
    k9, ip_per_start, _ = _profile({"K9": 13.38, "IP": 30.0,
                                    "games_started": 4, "games_pitched": 24})
    assert ip_per_start is None


def test_missing_games_pitched_keeps_the_old_behavior():
    # Old cached rows carry no games_pitched — the quotient stands (no basis
    # to distrust it), so nothing regresses while the cache turns over.
    k9, ip_per_start, _ = _profile({"K9": 8.0, "IP": 60.0,
                                    "games_started": 10})
    assert ip_per_start == 6.0


def test_a_pitcher_with_no_known_workload_is_not_priced_at_all():
    """The Montgomery class, resolved honestly. A contaminated IP÷GS is
    rejected upstream, and the strikeouts model then has NO workload for him —
    so it abstains instead of substituting a league-typical 5.3 innings, which
    was a specific claim about his outing built from nothing.

    Its sibling ``pitcher_outs`` has always abstained on this exact input; the
    two models now agree (CLAUDE.md RULE 1)."""
    from niches.mlb.models.pitcher_outs import _expected_ip as outs_ip
    from niches.mlb.models.pitcher_strikeouts import _expected_ip as k_ip

    assert k_ip({}, None) is None
    assert outs_ip({}, None) is None          # the model that always did this
    # A real workload from either source still prices, and is clamped.
    assert k_ip({"expected_ip": 6.0}, None) == 6.0
    assert k_ip({}, 6.2) == 6.2
    assert k_ip({"expected_ip": 12.0}, None) == 7.5     # sane ceiling
    assert k_ip({"expected_ip": "junk"}, None) is None
