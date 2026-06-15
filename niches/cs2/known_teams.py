"""Curated CS2 team aliases — display name / shortcode → canonical team name.

This is DATA, not logic (mirrors ``niches/chess/known_handles.py``). The
``CS2TeamResolver`` consults it BEFORE any fuzzy matching so a team listed under
a reshuffle/rebrand alias still resolves to the canonical name PandaScore knows
— instead of the quant saying "insufficient match history" and falling back to
a 0.50 prior.

It exists because the auditor caught real CS2 data being discarded by exact-
string matching: TDK ("tropa do kingui"), Coalesce ("ex-coalesce"), and others.
Same root-cause class as the chess handle-resolution bug.

Living document — extend it as the auditor surfaces new aliases. Keys are
normalized (lowercase, stripped); values are the canonical team name.
"""

from __future__ import annotations

KNOWN_TEAM_ALIASES: dict[str, str] = {
    "tdk": "tropa do kingui",
    "tropa do kingui": "tropa do kingui",
    "coalesce": "ex-coalesce",
    "ex-coalesce": "ex-coalesce",
    "navi": "natus vincere",
    "natus vincere": "natus vincere",
    "g2": "g2 esports",
    "g2 esports": "g2 esports",
    "faze": "faze clan",
    "faze clan": "faze clan",
    "vitality": "team vitality",
    "team vitality": "team vitality",
    "spirit": "team spirit",
    "team spirit": "team spirit",
    "mouz": "mouz",
    "mousesports": "mouz",
    "the mongolz": "the mongolz",
    "mongolz": "the mongolz",
    # Extend as the auditor finds more aliases.
}


def known_team_alias(display_name: str) -> str | None:
    """Canonical team name for a display name / shortcode (case-insensitive),
    or None when not in the curated map. Pure lookup — no I/O."""
    if not display_name:
        return None
    return KNOWN_TEAM_ALIASES.get(display_name.strip().lower())
