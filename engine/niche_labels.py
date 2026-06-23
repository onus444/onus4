"""Niche-aware outcome labels for surfaces without a live Niche instance.

The dashboard and activity feed are read-only SQL views — they don't construct
niche plugin objects. This module is the thin routing layer: delegate to the
niche's own label module when one exists, otherwise fall back to the generic
base-niche behavior on the YES-side subject code.
"""

from __future__ import annotations

from engine.outcome_labels import OutcomeLabels, default_outcome_labels

# Niches with bespoke label logic register here. Adding a niche = one import.
_NICHE_LABEL_HANDLERS: dict = {}


def _register_handlers() -> None:
    if _NICHE_LABEL_HANDLERS:
        return
    from niches.mlb.labels import outcome_labels_from_metadata as mlb_labels
    _NICHE_LABEL_HANDLERS["mlb"] = mlb_labels


def prop_line_label(threshold, threshold_mode, stat: str = "") -> str:
    """MLB prop line text ('2+ total bases', 'over 5.5 strikeouts') for read-only
    surfaces that have no Niche instance. Delegates to the niche's single source
    of truth so the dashboard never re-derives (and can't re-introduce) the line
    rounding rule."""
    from niches.mlb.labels import prop_line_label as mlb_prop_line_label
    return mlb_prop_line_label(threshold, threshold_mode, stat)


def outcome_labels_for_niche(niche: str, meta: dict) -> OutcomeLabels:
    """Plain-language YES/NO meaning for a market, keyed by niche name."""
    _register_handlers()
    handler = _NICHE_LABEL_HANDLERS.get(niche)
    if handler is not None:
        return handler(meta)
    subject_a = (meta.get("player_a") or meta.get("team_a")
                 or meta.get("subject_a") or meta.get("subject_team"))
    mtype = (meta.get("market_type") or meta.get("match_type") or "").lower()
    if mtype in ("total_runs", "total_maps", "over_under"):
        return OutcomeLabels(subject=None, yes="YES", no="NO")
    return default_outcome_labels(subject_a)
