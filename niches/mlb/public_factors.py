"""MLB's factor stamps → the shared public evidence names.

Single responsibility: alias the multiplier factors MLB's models already
compute (under per-model internal names like ``statcast_tb_factor`` /
``umpire_k_factor``) onto the documented public evidence keys
(``output_feed.evidence.EVIDENCE_FIELDS``), one concept per public key. This
is what plugs MLB into everything the public shape feeds: the site's 'why'
chips, the drivers, and the attribution loop that grades each factor on its
settled record — basketball got all of that for free because its internal
names already matched; MLB needed this one translation.

Pure: evidence dict in, evidence dict out (a copy with aliases added). The
internal keys stay untouched — the ledger/training record keeps the model's
own vocabulary; only the public alias is additive. An existing public key is
never overwritten.
"""

from __future__ import annotations

# public key -> the internal spellings, first present wins. Every concept is a
# MULTIPLIER on the projection (1.0 = neutral), matching the public contract.
PUBLIC_ALIASES: dict[str, tuple[str, ...]] = {
    # The opposing starter's suppression/boost on this batter's stat.
    "opposing_pitcher_factor": ("pitcher_factor",),
    # Batter-vs-pitcher handedness split. Internal name already public-ready.
    "platoon_factor": ("platoon_factor",),
    # The park's effect on this stat (HR/TB especially).
    "park_factor": ("park_factor",),
    # Statcast expected-stats form (xBA/xSLG/whiff), per prop type internally.
    "statcast_factor": ("statcast_hits_factor", "statcast_tb_factor",
                        "statcast_k_factor", "statcast_hr_factor"),
    # The pitcher's arsenal vs this batter's profile, per prop type internally.
    "pitch_mix_factor": ("pitch_mix_hits_factor", "pitch_mix_k_factor",
                         "pitch_mix_hr_factor"),
    # Home-plate umpire's called-strike/hit environment.
    "umpire_factor": ("umpire_k_factor", "umpire_hits_factor"),
    # The opposing LINEUP's profile (e.g. team K%) — distinct from the starter.
    "opponent_lineup_factor": ("opp_factor",),
}


def stamp_public_factors(evidence: dict | None) -> dict:
    """The evidence dict with the public factor aliases added (a new dict;
    input untouched). Only real numbers alias; an already-set public key wins;
    absent internals stamp nothing (absent factors stay absent — never faked
    to 1.0)."""
    ev = dict(evidence or {})
    for public, internals in PUBLIC_ALIASES.items():
        if ev.get(public) is not None:
            continue
        for key in internals:
            val = ev.get(key)
            if isinstance(val, (int, float)):
                ev[public] = float(val)
                break
    return ev
