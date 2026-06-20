"""MLB cross-source identity: team key crosswalk + player external-id linkage."""

from niches.mlb.identity import MLBIdentity
from niches.mlb.known_teams import (sportsdataio_key, team_by_sportsdataio_key)
from store.market_memory import MarketMemory


# ----------------------------------------------------------- team crosswalk
def test_sportsdataio_key_overrides_and_roundtrip():
    # Arizona and Athletics differ from the Kalshi short; the rest match.
    assert sportsdataio_key(109) == "ARI"      # Kalshi AZ
    assert sportsdataio_key(133) == "OAK"      # Kalshi ATH
    assert sportsdataio_key(147) == "NYY"
    # Reverse lookup resolves to the same canonical team.
    tid, name, short = team_by_sportsdataio_key("OAK")
    assert tid == 133 and name == "Athletics"
    assert team_by_sportsdataio_key("ZZZ") is None


def test_identity_resolves_team_by_sportsdataio_key():
    ident = MLBIdentity()
    rec = ident.resolve_team_by_sportsdataio_key("NYY")
    assert rec["team_id"] == 147
    assert rec["canonical_name"] == "New York Yankees"
    # Full names (as The Odds API gives) resolve through the alias crosswalk.
    assert ident.resolve_team("Los Angeles Dodgers")["team_id"] == 119


# ----------------------------------------------------------- player linkage
def test_link_external_ids_persists_and_reverse_resolves(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem.sqlite"))
    repo = mem.mlb_players
    # Seed the identity hub (mlb_id), then attach external provider keys.
    repo.upsert_identity("aaron judge", display_name="Aaron Judge",
                         mlb_id=592450, team_id=147)
    repo.link_external_ids("aaron judge", sportsdataio_id="100",
                           odds_api_name="Aaron Judge")
    row = repo.get_by_name("aaron judge")
    assert row["sportsdataio_id"] == "100"
    assert row["odds_api_name"] == "Aaron Judge"
    assert row["mlb_id"] == 592450             # hub preserved
    # The reverse SportsDataIO lookup finds the same person.
    assert repo.get_by_sportsdataio_id("100")["mlb_id"] == 592450
    mem.close()


def test_identity_link_player_external_ids_via_facade(tmp_path):
    mem = MarketMemory(str(tmp_path / "mem2.sqlite"))
    ident = MLBIdentity(memory=mem)
    ident.link_player_external_ids("Shohei Ohtani", mlb_id=660271,
                                   sportsdataio_id=200)
    assert mem.mlb_players.get_by_sportsdataio_id("200")["mlb_id"] == 660271
    mem.close()
