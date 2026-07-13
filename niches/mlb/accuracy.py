"""MLB binding of the accuracy receipts (core: ``props_core.receipts``).

The receipt shape (projected vs actual, cleared_by, the honest note) is
sport-agnostic; the ONE MLB ingredient is the stat noun per market type, bound
here. ``build_receipt`` keeps its original MLB signature.
"""

from props_core.receipts import build_receipt as _build_receipt

# market_type -> the stat noun receipts speak in (falls back to expected_stat).
_STAT_LABEL = {
    "player_strikeouts": "strikeouts",
    "player_pitcher_outs": "outs",
    "player_hits": "hits",
    "player_home_run": "home runs",
    "player_total_bases": "total bases",
    "player_stolen_bases": "stolen bases",
    "player_hits_runs_rbis": "hits+runs+RBIs",
    "player_walks": "walks",
}


def build_receipt(row: dict) -> dict | None:
    return _build_receipt(
        row, stat_label_fn=lambda mt: _STAT_LABEL.get(str(mt), ""))
