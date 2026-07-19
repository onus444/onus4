"""Basketball's data ledger — which data layers were PRESENT at build time.

Single responsibility: derive ``layers_present`` (the data-audit vocabulary)
for one basketball angle from the build context the thesis already holds.
Basketball factors default to a neutral 1.0 when their data is missing, so
presence can NOT be read back off the factor values — it must be stamped
here, at build time, from what the ctx actually carried. Pure: inputs in,
a sorted list out.
"""

from __future__ import annotations


def layers_present(ctx: dict, b: dict, n_games, line_source) -> list[str]:
    """The data layers this angle was actually built with:

    - ``gamelog``        a real game sample (5+ games) behind the rates
    - ``stat_env``       the per-stat opponent environment table was warm
    - ``consensus_line`` a market consensus line priced this prop
    - ``odds_board``     the game matched the featured odds board (margin/total)
    - ``schedule``       the rest/B2B schedule book was warm
    - ``usage_official`` official usage rates backed the usage weighting
    - ``injuries``       the injury report was fetched for the slate
    - ``venue_split``    tonight's home/away side was known
    """
    layers = []
    try:
        if int(n_games or 0) >= 5:
            layers.append("gamelog")
    except (TypeError, ValueError):
        pass
    if ctx.get("stat_env"):
        layers.append("stat_env")
    if str(line_source or "") == "consensus":
        layers.append("consensus_line")
    if (b or {}).get("margin") is not None:
        layers.append("odds_board")
    if ctx.get("schedule_book"):
        layers.append("schedule")
    if (b or {}).get("usage_by_name"):
        layers.append("usage_official")
    if ctx.get("injuries_by_team"):
        layers.append("injuries")
    if (b or {}).get("tonight_home") is not None:
        layers.append("venue_split")
    return sorted(layers)
