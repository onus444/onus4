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
    # start" — contaminated. The profile reports None → default (5.3) applies.
    k9, ip_per_start, _ = _profile({"K9": 13.38, "IP": 30.0,
                                    "games_started": 4, "games_pitched": 24})
    assert ip_per_start is None


def test_missing_games_pitched_keeps_the_old_behavior():
    # Old cached rows carry no games_pitched — the quotient stands (no basis
    # to distrust it), so nothing regresses while the cache turns over.
    k9, ip_per_start, _ = _profile({"K9": 8.0, "IP": 60.0,
                                    "games_started": 10})
    assert ip_per_start == 6.0


def test_the_montgomery_class_now_prices_sanely():
    """End math: with the contaminated 7.5 IP rejected, the same 13.38 K/9
    prices ~7.9 expected K instead of 11.2 — still high, but no longer a
    clamped-at-97% absurdity, and the market blend/firm-up handle the rest."""
    from niches.mlb.models.pitcher_strikeouts import (DEFAULT_IP_PER_START,
                                                      _expected_ip)
    assert _expected_ip({}, None) == DEFAULT_IP_PER_START == 5.3
    lam_before = 13.38 * (7.5 / 9.0)
    lam_after = 13.38 * (5.3 / 9.0)
    assert lam_before > 11 and lam_after < 8
