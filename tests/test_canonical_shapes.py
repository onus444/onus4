"""Canonical shapes: factories guarantee a non-None meta, helpers behave, and
the provenance side-channel records only when seeded (Sprint 15)."""

from data_normalization.canonical_shapes import (CanonicalMeta, InjuryReport,
                                                  MarketOdds, PlayerStats,
                                                  TeamStats, WeatherSnapshot,
                                                  record_consulted)


def test_meta_factories():
    ok = CanonicalMeta.ok("mlb_stats_api", {"team_id": 147})
    assert ok.is_empty is False and ok.empty_reason == "ok"
    assert ok.as_dict()["source"] == "mlb_stats_api"

    empty = CanonicalMeta.empty("mlb_stats_api", "season_no_data_yet", "no games")
    assert empty.is_empty is True
    assert empty.empty_reason == "season_no_data_yet"
    assert empty.as_dict()["empty_detail"] == "no games"


def test_every_shape_has_non_none_meta_by_default():
    # The reference design left meta=None (would crash has_runs_data); the
    # factory default must always produce a usable meta.
    for shape in (TeamStats(), PlayerStats(), WeatherSnapshot(), InjuryReport(),
                  MarketOdds()):
        assert shape.meta is not None
        assert shape.meta.is_empty is True


def test_team_stats_has_runs_data():
    full = TeamStats(points_scored=700, points_allowed=650,
                     meta=CanonicalMeta.ok("mlb_stats_api"))
    assert full.has_runs_data() is True

    # Empty meta → never "has data" even if fields are somehow set.
    empty = TeamStats.empty("mlb_stats_api", "season_no_data_yet")
    assert empty.has_runs_data() is False
    assert empty.meta.empty_reason == "season_no_data_yet"

    # Missing one side → not enough for Pythagorean.
    half = TeamStats(points_scored=700, meta=CanonicalMeta.ok("mlb_stats_api"))
    assert half.has_runs_data() is False


def test_empty_classmethods_carry_identity():
    ts = TeamStats.empty("mlb_stats_api", "source_unavailable", "boom",
                         team_id="147", season=2026)
    assert ts.team_id == "147" and ts.season == 2026
    assert ts.meta.empty_reason == "source_unavailable"

    ps = PlayerStats.empty("chesscom", "entity_not_found",
                           player_name="ghost")
    assert ps.player_name == "ghost" and ps.meta.is_empty


def test_record_consulted_only_when_bucket_seeded():
    meta = CanonicalMeta.ok("mlb_stats_api")
    # No bucket → no-op, no crash.
    record_consulted({}, meta)
    record_consulted({"data_sources_consulted": "not a list"}, meta)

    ctx = {"data_sources_consulted": []}
    record_consulted(ctx, meta, CanonicalMeta.empty("espn_api", "disabled"))
    assert len(ctx["data_sources_consulted"]) == 2
    assert ctx["data_sources_consulted"][0]["source"] == "mlb_stats_api"
    assert ctx["data_sources_consulted"][1]["empty_reason"] == "disabled"
