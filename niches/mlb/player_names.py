"""Canonical MLB player-name normalization.

Single responsibility: turn the many spellings of a player's name (accents,
generational suffixes, punctuation, casing, whitespace) into ONE stable key the
persistent player store can index on, so 'José Ramírez', 'Jose Ramirez', and
'Jose Ramirez Jr.' all resolve to the same row. Pure string logic — no I/O, no
niche coupling beyond MLB's name conventions.
"""

from __future__ import annotations

import unicodedata

# Generational suffixes that are noise for identity matching.
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def normalize_player_name(name: str) -> str:
    """A name folded for stable identity matching: accents removed
    (José -> jose), punctuation dropped, lowercased, generational suffixes
    stripped, whitespace collapsed. '' for an empty/None name."""
    if not name:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(name))
    ascii_name = "".join(c for c in decomposed if not unicodedata.combining(c))
    cleaned = "".join(c if (c.isalnum() or c.isspace()) else " "
                      for c in ascii_name.lower())
    parts = [p for p in cleaned.split() if p and p not in _NAME_SUFFIXES]
    return " ".join(parts)
