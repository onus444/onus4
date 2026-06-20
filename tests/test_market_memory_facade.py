"""Guard test for the MarketMemory facade.

MarketMemory is intentionally a logic-free facade over store.db.Database and the
store/repos/* repositories. This test mechanically enforces that invariant so
the god object can never re-form: every public method must be a single
delegating call rooted at ``self`` (``return self.<repo>.<method>(...)``), never
a place where business logic accretes. New persistence behavior must go in a
repository, not here.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from store.db import Database
from store.market_memory import MarketMemory


def _public_methods():
    src = textwrap.dedent(inspect.getsource(MarketMemory))
    classdef = ast.parse(src).body[0]
    assert isinstance(classdef, ast.ClassDef)
    for node in classdef.body:
        if isinstance(node, ast.FunctionDef):
            yield node


def test_every_public_method_is_a_single_delegation():
    offenders = []
    for node in _public_methods():
        name = node.name
        # __init__ wires the repos; private connection-surface methods are the
        # only sanctioned plumbing. Everything else must be a pure delegation.
        if name == "__init__" or name.startswith("_"):
            continue
        body = list(node.body)
        # Drop a leading docstring if present.
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            body = body[1:]
        if len(body) != 1:
            offenders.append(f"{name}: {len(body)} statements (must be 1)")
            continue
        stmt = body[0]
        call = stmt.value if isinstance(stmt, (ast.Return, ast.Expr)) else None
        if not isinstance(call, ast.Call) or not isinstance(call.func,
                                                            ast.Attribute):
            offenders.append(f"{name}: not a delegating call")
            continue
        root = call.func
        while isinstance(root, ast.Attribute):
            root = root.value
        if not (isinstance(root, ast.Name) and root.id == "self"):
            offenders.append(f"{name}: call not rooted at self")
    assert not offenders, "Facade must hold zero logic:\n" + "\n".join(offenders)


def test_repositories_are_exposed_as_attributes(tmp_path):
    mem = MarketMemory(str(tmp_path / "m.sqlite"))
    try:
        for attr in ("markets", "series", "data_requests", "web_search",
                     "learnings", "calibration", "players", "mlb_players",
                     "titled_tuesday", "ai_cache", "capabilities", "decisions",
                     "suggestions", "audit", "startup", "system",
                     "subject_ratings"):
            assert hasattr(mem, attr), f"missing repo attribute: {attr}"
        # The core is a single shared Database (one connection / lock / WAL).
        assert isinstance(mem._db, Database)
        assert mem.markets._db is mem._db
        assert mem.decisions._db is mem._db
    finally:
        mem.close()


def test_delegation_round_trips_through_a_repo(tmp_path):
    """A write via the flat facade method is visible via the repo, and vice
    versa — proving they address the same shared connection."""
    mem = MarketMemory(str(tmp_path / "m.sqlite"))
    try:
        mem.mark_capability_added("schedule_resolver", "mlb")
        assert mem.has_capability("schedule_resolver", "mlb") is True
        # Repo path sees the same row the facade wrote.
        assert mem.capabilities.has_capability("schedule_resolver", "mlb") is True
        # Facade path sees what the repo writes.
        mem.capabilities.mark_capability_added("game_resolution", "mlb")
        assert mem.has_capability("game_resolution", "mlb") is True
    finally:
        mem.close()


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-v"])
