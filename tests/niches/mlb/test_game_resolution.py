"""Authoritative game resolution: the single wrong-game guard every MLB model
keys off. Verifies API-derived home/away, the mismatch/not-published/unresolved
branches, probable-starter extraction, and the metadata round-trip the niche
stamps and the models read back."""

import types

from niches.mlb.game_resolution import (
    UNRESOLVED_TEAMS,
    GameResolution,
    MLBGameResolver,
    resolution_from_metadata,
)
from niches.mlb.niche import MLBNiche
from niches.mlb.research_tools import MLBResearchTools
from niches.mlb.schedule_resolver import MATCHED, MISMATCH, NOT_PUBLISHED

# CLE away, MIL home in the ticker convention.
CLE, MIL = 114, 158


class _Resolver:
    def __init__(self, mapping):
        self._m = mapping

    def resolve(self, code):
        tid = self._m.get(code)
        if tid is None:
            return None
        return {"team_id": tid, "canonical_name": code, "kalshi_short": code}


class _API:
    def __init__(self, games):
        self._games = games

    def get_schedule(self, start, end=None):
        return list(self._games)


def _game(home_id, away_id, date="2026-06-18"):
    return {"game_id": 776655, "game_date": date,
            "game_datetime": f"{date}T18:10:00Z", "home_id": home_id,
            "away_id": away_id, "venue": "American Family Field",
            "probable_pitcher_home": "Freddy Peralta",
            "probable_pitcher_home_id": 642547,
            "probable_pitcher_away": "Tanner Bibee",
            "probable_pitcher_away_id": 676440}


_RESOLVER = _Resolver({"CLE": CLE, "MIL": MIL})
_H2H_META = {"subject_team": "MIL", "opponent_team": "CLE", "team_a": "MIL",
             "team_b": "CLE", "is_home": True, "game_date": "2026-06-18"}


def test_matched_subject_home_derives_authoritative_home_and_starters():
    api = _API([_game(home_id=MIL, away_id=CLE)])
    res = MLBGameResolver(_RESOLVER, api).resolve(dict(_H2H_META))
    assert res.status == MATCHED
    assert res.is_home is True
    assert res.home_id == MIL and res.away_id == CLE
    assert res.venue == "American Family Field"
    assert res.game_pk == 776655
    # Subject is home → subject's starter is the home starter.
    assert res.probable_pitcher_subject == "Freddy Peralta"
    assert res.probable_pitcher_opponent == "Tanner Bibee"


def test_matched_subject_away_flips_is_home_and_starters():
    # Schedule says CLE hosts MIL — the OPPOSITE of the ticker's is_home=True.
    api = _API([_game(home_id=CLE, away_id=MIL)])
    res = MLBGameResolver(_RESOLVER, api).resolve(dict(_H2H_META))
    assert res.status == MATCHED
    assert res.is_home is False
    assert res.probable_pitcher_subject == "Tanner Bibee"   # MIL is away now


def test_mismatch_when_slate_published_without_pairing():
    # The 18th is published, but MIL's opponent is some other team (999), not CLE.
    api = _API([_game(home_id=MIL, away_id=999)])
    res = MLBGameResolver(_RESOLVER, api).resolve(dict(_H2H_META))
    assert res.status == MISMATCH
    assert res.is_mismatch is True


def test_not_published_when_schedule_empty():
    res = MLBGameResolver(_RESOLVER, _API([])).resolve(dict(_H2H_META))
    assert res.status == NOT_PUBLISHED
    assert res.is_home is None          # ticker value stands; caller falls back


def test_unresolved_teams_when_code_unknown():
    meta = {**_H2H_META, "subject_team": "ZZZ", "team_a": "ZZZ"}
    res = MLBGameResolver(_RESOLVER, _API([])).resolve(meta)
    assert res.status == UNRESOLVED_TEAMS


def test_totals_shape_resolves_without_subject_is_home():
    # total_runs metadata carries away/home, no subject perspective.
    meta = {"team_a": "CLE", "team_b": "MIL", "away_team": "CLE",
            "home_team": "MIL", "game_date": "2026-06-18"}
    res = MLBGameResolver(_RESOLVER, _API([_game(home_id=MIL, away_id=CLE)])
                          ).resolve(meta)
    assert res.status == MATCHED
    assert res.is_home is None          # totals have no subject perspective
    assert res.game_pk == 776655


def test_metadata_patch_round_trips():
    api = _API([_game(home_id=CLE, away_id=MIL)])
    res = MLBGameResolver(_RESOLVER, api).resolve(dict(_H2H_META))
    patch = res.metadata_patch()
    # Authoritative home/away overrides the ticker's is_home.
    assert patch["is_home"] is False
    assert patch["resolved_is_home"] is False
    assert patch["resolved_game_pk"] == 776655
    # A model reading the stamped metadata reconstructs the same resolution.
    restored = resolution_from_metadata({**_H2H_META, **patch})
    assert restored is not None
    assert restored.status == MATCHED
    assert restored.is_home is False
    assert restored.home_id == CLE


def test_resolution_from_metadata_none_when_not_resolved():
    assert resolution_from_metadata(dict(_H2H_META)) is None


# --------------------------------------------------------- AI research tool
def test_ai_get_game_schedule_returns_authoritative_matchup():
    api = _API([_game(home_id=MIL, away_id=CLE)])
    tools = MLBResearchTools(_RESOLVER, source_getter=lambda name: api)
    out = tools.get_game_schedule(
        {"ticker": "KXMLBGAME-26JUN181410CLEMIL-MIL"})
    assert out["is_empty"] is False
    assert out["schedule_status"] == MATCHED
    assert out["subject_is_home"] is True
    assert out["home_team_id"] == MIL
    assert out["probable_pitcher_subject"] == "Freddy Peralta"


def test_ai_get_game_schedule_reports_parse_failure():
    tools = MLBResearchTools(_RESOLVER, source_getter=lambda name: _API([]))
    out = tools.get_game_schedule({"ticker": "NOT-A-TICKER"})
    assert out["is_empty"] is True
    assert out["empty_reason"] == "parse_failed"


def test_ai_schedule_tool_registered():
    tools = MLBResearchTools(_RESOLVER, source_getter=lambda name: _API([]))
    assert "get_game_schedule" in tools.tools()


# --------------------------------------------------- niche-level protection
def test_niche_abstains_on_mismatch_for_every_model(monkeypatch):
    """The whole point of centralizing resolution: a published-but-contradicting
    slate aborts the market BEFORE any model runs, so total_runs and
    series_winner (which never validated before) are now protected too."""
    import niches.mlb.niche as niche_mod

    class _MismatchResolver:
        def __init__(self, *a, **k):
            pass

        def resolve(self, meta):
            return GameResolution(MISMATCH, note="slate published, pairing absent")

    monkeypatch.setattr(niche_mod, "MLBGameResolver", _MismatchResolver)
    monkeypatch.setattr(niche_mod, "get_source", lambda name: None)
    niche = MLBNiche(config=types.SimpleNamespace())

    for meta in (
        {"market_type": "total_runs", "team_a": "CLE", "team_b": "MIL",
         "threshold": 8.5, "game_date": "2026-06-18"},
        {"market_type": "series_winner", "subject_team": "MIL",
         "opponent_team": "CLE", "game_date": "2026-06-18"},
        {"market_type": "match_winner", "subject_team": "MIL",
         "opponent_team": "CLE", "game_date": "2026-06-18"},
    ):
        market = types.SimpleNamespace(
            market_id="KX-TEST", venue="paper", metadata=dict(meta))
        assert niche.predict(market) is None
