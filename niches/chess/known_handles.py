"""Curated chess display-name → canonical site-handle crosswalk.

This is DATA, not logic. The PlayerResolver consults ``KNOWN_TT_HANDLES``
BEFORE any fuzzy / substring matching so the recurring elite Titled Tuesday
pool always resolves to its verified handle — even when the titled-player
crosswalk bootstrap hasn't finished, and regardless of any junk provisional
account that happens to share a surname.

It exists because the auditor caught elite GMs (Sevian, Keymer, Wesley So, ...)
resolving to 600-rated provisional stub accounts in production: the only robust
fix for the recurring TT pool is an explicit, verified map that short-circuits
the heuristics entirely.

Living document — extend it as new TT regulars appear. Keys are the market
display name (matched case-insensitively); values are the canonical
lowercase Chess.com handle.
"""

from __future__ import annotations

KNOWN_TT_HANDLES: dict[str, str] = {
    "Magnus Carlsen": "magnuscarlsen",
    "Hikaru Nakamura": "hikaru",
    "Wesley So": "gmwso",
    "Vincent Keymer": "vincentkeymer",
    "Sam Sevian": "samsevian",
    "Sina Movahed": "sinamovahed",
    "Rasmus Svane": "rasmussvane",
    "Vladislav Artemiev": "vladimirovich9000",
    "Seyyed Mohammad Amin Tabatabaei": "tabatabaei",
    "Shamsiddin Vokhidov": "shvokhidov",
    "Sam Shankland": "samshankland",
    "Daniil Dubov": "duhless",
    "Alireza Firouzja": "firouzja2003",
    "Levon Aronian": "lachesisq",
    # Extend as new Titled Tuesday regulars appear.
}


def known_handle(display_name: str) -> str | None:
    """The curated canonical handle for a display name (case-insensitive), or
    None when the name isn't in the curated pool. Pure lookup — no I/O."""
    if not display_name:
        return None
    target = display_name.strip().lower()
    for name, handle in KNOWN_TT_HANDLES.items():
        if name.lower() == target:
            return handle
    return None
