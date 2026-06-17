"""Filesystem grounding for auditor suggestions.

Single responsibility: decide whether a `code`/`test` suggestion's cited source
file actually exists in this repository. The auditor LLM is shown only prediction
reasoning text — never the codebase — so it routinely invents plausible-but-
nonexistent module paths (e.g. it cites ``niches/mlb/feature_builder.py`` and
``niches/mlb/market_parser.py`` when the real files are ``ticker_parser.py`` /
``team_resolver.py`` / ``models/match_winner.py``). A code suggestion that points
at a file that does not exist anywhere in the tree is almost always a
hallucination — and, because the fabricated filename is part of the dedupe key,
it resurfaces forever as a "new" issue. Dropping these before they reach the
operator's queue is the single highest-leverage noise cut for the auditor.

Deliberately narrow and conservative: it only filters the ONE failure mode it can
prove — a fabricated ``.py`` filename. Suggestions with no checkable path (prompt
/ config / data_source / architecture findings, model names, blank modules) are
always kept. Reads the filesystem only — no LLM, no store, no niche imports — and
``repo_root`` is injectable so it is pure and unit-testable.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

# Categories whose ``affected_module`` is expected to name a real source file.
_PATH_CATEGORIES = frozenset({"code", "test"})

# A token that names a Python source file (``foo.py`` or ``a/b/foo.py``).
_PY_FILE = re.compile(r"[A-Za-z0-9_]+\.py")

# Directories never worth scanning for source files (and slow / huge).
_IGNORE_DIRS = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "env", "__pycache__",
    "node_modules", ".cursor", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "site-packages", "dist", "build", ".eggs",
})

# Cache of repo_root → set of every .py basename, so a busy audit cycle scans
# the tree at most once. Keyed by the resolved absolute path string.
_BASENAME_CACHE: dict[str, frozenset[str]] = {}


def _repo_root() -> Path:
    """The repository root (the parent of this ``audit/`` package)."""
    return Path(__file__).resolve().parents[1]


def repo_py_basenames(repo_root: Path | None = None) -> frozenset[str]:
    """Every ``*.py`` filename (basename only) present anywhere in the repo,
    excluding vendored / cache directories. Cached per repo_root."""
    root = (repo_root or _repo_root()).resolve()
    key = str(root)
    cached = _BASENAME_CACHE.get(key)
    if cached is not None:
        return cached
    names: set[str] = set()
    for path in root.rglob("*.py"):
        if any(part in _IGNORE_DIRS for part in path.parts):
            continue
        names.add(path.name)
    frozen = frozenset(names)
    _BASENAME_CACHE[key] = frozen
    return frozen


def cited_py_files(module: str | None) -> list[str]:
    """The ``.py`` filenames a module string references, by basename.

    The auditor often lists several files in one field (``a.py + b.py``,
    ``a.py and b.py``, ``a.py, b.py``) and decorates them with directories and
    parentheticals; we only need the basenames to check existence."""
    if not module:
        return []
    out: list[str] = []
    for match in _PY_FILE.findall(module):
        # Basename only — a wrong directory ("niches/mlb/market_parser.py") is
        # still caught as long as the FILENAME doesn't exist anywhere.
        out.append(match.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    return out


def is_grounded(category: str | None, affected_module: str | None,
                repo_root: Path | None = None) -> bool:
    """True unless this is a code/test finding that cites at least one Python
    filename and NONE of the cited filenames exist anywhere in the repo.

    Conservative by design: a finding that names one real file plus a
    hallucinated companion is kept (the real half makes it actionable), and a
    finding that cites no ``.py`` file at all is always kept (we can't prove a
    fabrication, so we don't filter it)."""
    cat = str(category or "").strip().lower()
    if cat not in _PATH_CATEGORIES:
        return True
    cited = cited_py_files(affected_module)
    if not cited:
        return True
    known = repo_py_basenames(repo_root)
    return any(name in known for name in cited)


def payload_is_grounded(payload: dict, repo_root: Path | None = None) -> bool:
    """Grounding check for a raw auditor ``record_suggestion`` tool payload."""
    payload = payload or {}
    return is_grounded(payload.get("category"),
                       payload.get("affected_module"), repo_root)


def filter_grounded_payloads(payloads, repo_root: Path | None = None
                             ) -> tuple[list[dict], list[dict]]:
    """Partition raw auditor suggestion payloads into ``(grounded, dropped)``.

    ``dropped`` are code/test findings citing only fabricated filenames; the
    caller records only the grounded ones (and should log the dropped count so
    the filtering is observable)."""
    grounded: list[dict] = []
    dropped: list[dict] = []
    for payload in (payloads or []):
        target = grounded if payload_is_grounded(payload, repo_root) else dropped
        target.append(payload)
    return grounded, dropped
