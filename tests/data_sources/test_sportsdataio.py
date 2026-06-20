"""SportsDataIO gating — built but disabled; never serves scrambled numbers."""

import types

from data_normalization.normalizers.sportsdataio import SportsDataIONormalizer
from data_sources.sportsdataio import SportsDataIOSource


def _cfg(**over):
    base = {"sportsdataio_api_base": "https://example.test/v3/mlb",
            "sportsdataio_api_key": "KEY", "sportsdataio_enabled": False,
            "sportsdataio_allow_identity_only": False,
            "sportsdataio_cache_seconds": 3600}
    base.update(over)
    return types.SimpleNamespace(**base)


def test_disabled_by_default_serves_nothing():
    src = SportsDataIOSource(_cfg())
    assert src.fetch({"kind": "teams"})["backend"] == "disabled"
    assert src.fetch({"kind": "players"})["backend"] == "disabled"
    assert src.health_check().healthy is False


def test_no_key_degrades():
    src = SportsDataIOSource(_cfg(sportsdataio_api_key=""))
    assert src.fetch({"kind": "teams"})["backend"] == "nokey"
    assert src.health_check().healthy is False


def test_identity_only_allows_identity_blocks_numbers():
    src = SportsDataIOSource(_cfg(sportsdataio_allow_identity_only=True))
    # Identity kinds are allowed (the kind passes the gate; network is the only
    # thing missing in a unit context).
    assert src._kind_allowed("teams") is True
    assert src._kind_allowed("players") is True
    # A numeric/stats kind is still blocked — never serve scrambled trial data.
    assert src._kind_allowed("player_season_stats") is False
    assert src.fetch({"kind": "player_season_stats"})["backend"] == \
        "scrambled_blocked"
    assert src.health_check().healthy is True


def test_enabled_paid_allows_all_kinds():
    src = SportsDataIOSource(_cfg(sportsdataio_enabled=True))
    assert src._kind_allowed("teams") is True
    assert src._kind_allowed("player_season_stats") is True


def test_normalizer_maps_identity_records():
    raw_players = {"backend": "api", "kind": "players", "data": [
        {"PlayerID": 100, "FirstName": "Aaron", "LastName": "Judge",
         "Team": "NYY", "Position": "RF", "Status": "Active"}]}
    src = SportsDataIOSource(_cfg(sportsdataio_enabled=True))
    recs = src.normalize(raw_players)
    assert recs[0]["sportsdataio_id"] == 100
    assert recs[0]["display_name"] == "Aaron Judge"
    assert recs[0]["team_key"] == "NYY"

    # The normalizer reports the gated/empty reason rather than raising.
    items, meta = SportsDataIONormalizer(None).get_team_identities()
    assert items == [] and meta.is_empty
