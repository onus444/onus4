"""Auditor suggestion grounding: drop code findings that cite fabricated files.

These cover the exact real-world failure the module exists for — the auditor
inventing ``niches/mlb/feature_builder.py`` / ``market_parser.py`` when the real
files are ``ticker_parser.py`` / ``team_resolver.py`` / ``models/match_winner.py``
— plus the conservative cases it must NOT filter.
"""

from __future__ import annotations

from audit.grounding import (
    cited_py_files,
    filter_grounded_payloads,
    is_grounded,
    payload_is_grounded,
)


def _real(repo_tmp, rel):
    p = repo_tmp / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# stub\n", encoding="utf-8")


def _repo(tmp_path):
    """A throwaway repo tree with a couple of real files and an ignored dir."""
    _real(tmp_path, "niches/mlb/ticker_parser.py")
    _real(tmp_path, "niches/mlb/team_resolver.py")
    _real(tmp_path, "niches/mlb/models/match_winner.py")
    _real(tmp_path, "niches/chess/player_resolver.py")
    # A vendored copy that must be ignored even though the name would "match".
    _real(tmp_path, ".venv/lib/market_parser.py")
    return tmp_path


def test_fabricated_filename_is_not_grounded(tmp_path):
    repo = _repo(tmp_path)
    # The single most-resurfaced phantom: a file that exists nowhere real.
    assert not is_grounded("code", "niches/mlb/market_parser.py", repo)
    assert not is_grounded("code",
                           "niches/mlb/feature_builder.py + market_parser.py",
                           repo)


def test_real_filename_is_grounded_even_with_wrong_directory(tmp_path):
    repo = _repo(tmp_path)
    # Right filename, wrong directory → still grounded (basename exists).
    assert is_grounded("code", "niches/mlb/models/ticker_parser.py", repo)
    assert is_grounded("code", "ticker_parser.py", repo)


def test_one_real_file_plus_hallucination_is_kept(tmp_path):
    repo = _repo(tmp_path)
    # player_resolver.py is real; the v2 token is not a .py file → kept.
    assert is_grounded(
        "code", "niches/chess/chess_tournament_winner_v2 + player_resolver.py",
        repo)


def test_non_code_categories_are_always_grounded(tmp_path):
    repo = _repo(tmp_path)
    # A confidence-policy finding cites no concrete file — never filtered.
    assert is_grounded("config", "shared confidence-aggregation / decision policy",
                       repo)
    assert is_grounded("prompt", "niches/mlb/nonexistent_prompt.py", repo)
    assert is_grounded("architecture", "market_parser.py", repo)


def test_blank_or_model_name_module_is_grounded(tmp_path):
    repo = _repo(tmp_path)
    assert is_grounded("code", "", repo)
    assert is_grounded("code", None, repo)
    # A model name (no .py) is not a checkable path.
    assert is_grounded("code", "mlb_match_winner_v2", repo)


def test_vendored_dirs_do_not_count_as_real(tmp_path):
    repo = _repo(tmp_path)
    # market_parser.py only exists under .venv → must be treated as absent.
    assert not is_grounded("code", "market_parser.py", repo)


def test_cited_py_files_extracts_basenames():
    files = cited_py_files("niches/mlb/feature_builder.py + market_parser.py")
    assert files == ["feature_builder.py", "market_parser.py"]
    assert cited_py_files("no files here") == []


def test_filter_partitions_payloads(tmp_path):
    repo = _repo(tmp_path)
    payloads = [
        {"category": "code", "affected_module": "niches/mlb/market_parser.py",
         "title": "phantom"},
        {"category": "code", "affected_module": "niches/mlb/ticker_parser.py",
         "title": "real"},
        {"category": "prompt", "affected_module": "anything", "title": "prompt"},
    ]
    grounded, dropped = filter_grounded_payloads(payloads, repo)
    assert [p["title"] for p in grounded] == ["real", "prompt"]
    assert [p["title"] for p in dropped] == ["phantom"]


def test_payload_is_grounded_tolerates_empty(tmp_path):
    assert payload_is_grounded({}, _repo(tmp_path))
