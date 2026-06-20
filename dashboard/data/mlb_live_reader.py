"""Read-only access to the MLB live board the niche publishes each scan.

The dashboard cannot import the niche (the slate + game-state logic lives behind
the import boundary), so the MLB niche writes a fully-assembled board — today's
games with their live/pregame/final state and the props it has identified — into
the ``mlb_live_board`` system_state key once per scan. This reader just loads that
snapshot for the route. No joins, no niche logic: the board arrives ready to
render.
"""

from __future__ import annotations

from dashboard.data import memory_reader as mem

_BOARD_KEY = "mlb_live_board"


def get_live_board(memory_path: str) -> dict:
    """The latest MLB live board, or an empty board when the niche hasn't
    published one yet (bot never ran / no MLB scan). Always returns the same
    shape so the template never branches on None."""
    board = mem.get_system_state(memory_path, key=_BOARD_KEY) or {}
    games = board.get("games") or []
    return {
        "as_of": board.get("as_of"),
        "games": games,
        "unmatched_props": board.get("unmatched_props") or [],
        "has_board": bool(board),
        "n_props": sum(len(g.get("props") or []) for g in games),
    }
