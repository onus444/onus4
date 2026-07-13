"""Basketball player identity repo: upsert-refresh by ESPN athlete id, the
normalized-name lookup the odds join uses, per-team reads — on the WNBA table."""

from store.market_memory import MarketMemory


def test_upsert_get_by_name_and_team():
    mem = MarketMemory(":memory:")
    try:
        repo = mem.wnba_players
        repo.upsert(2529130, "nneka ogwumike", "Nneka Ogwumike",
                    team_id=20, position="F", status="active")
        repo.upsert(555, "rhyne howard", "Rhyne Howard", team_id=3,
                    position="G", status="active")
        assert repo.get(2529130)["display_name"] == "Nneka Ogwumike"
        assert repo.by_name_key("rhyne howard")["player_id"] == 555
        # Refresh moves a traded/updated player, no duplicate row.
        repo.upsert(555, "rhyne howard", "Rhyne Howard", team_id=20,
                    position="G", status="out")
        assert repo.count() == 2
        howard = repo.get(555)
        assert howard["team_id"] == 20 and howard["status"] == "out"
        assert [p["player_id"] for p in repo.for_team(20)] == [2529130, 555]
        # Junk in, nothing out.
        repo.upsert(None, "x", "X")
        assert repo.count() == 2 and repo.get(None) is None
        assert repo.by_name_key("") is None
    finally:
        mem.close()
