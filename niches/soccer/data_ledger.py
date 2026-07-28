"""Soccer's data ledger — which data layers were PRESENT at build time.

Single responsibility: derive ``layers_present`` (the data-audit vocabulary)
for one soccer angle from the build context the thesis already holds. Like
basketball's, this must be stamped at build time: a factor that defaults to a
neutral 1.0 when its data is cold can't tell "present" from "missing" after
the fact. Pure: inputs in, a sorted list out.

The vocabulary is soccer's own (docs/epl_plan.md), so the data audit grades
exactly the sources this sport actually depends on — and answers, from
settled outcomes, which of them earn their keep.
"""

from __future__ import annotations


def layers_present(ctx: dict, b: dict, appearances, line_source) -> list[str]:
    """The data layers this angle was actually built with:

    - ``fpl``            the official FPL player record (rates + availability)
    - ``fpl_history``    per-gameweek history (recency), not just season totals
    - ``prior_season``   a completed season's per-90s (the cold-start priors)
    - ``multi_season``   TWO OR MORE completed seasons, recency-weighted
    - ``espn_box``       a real appearance sample from ESPN box lines
    - ``shot_history``   observed per-match shots (the only source there is)
    - ``consensus_line`` a market consensus line priced this prop
    - ``odds_board_3way`` the 3-way board matched (win/draw/win → game script)
    - ``xi_confirmed``   the starting XI was confirmed before we priced it
    - ``identity``       this player was CONFIRMED against the ESPN roster
    - ``roles``          the club's published set-piece orders were readable
    - ``opponent_env``   the per-stat opponent environment table was warm
    - ``congestion``     the fixture calendar (midweek/rotation risk) was warm
    """
    layers = []
    if (b or {}).get("fpl_record"):
        layers.append("fpl")
    try:
        if int(appearances or 0) >= 3:
            layers.append("fpl_history")
    except (TypeError, ValueError):
        pass
    if (b or {}).get("prior_season"):
        layers.append("prior_season")
    try:
        if int((b or {}).get("prior_seasons") or 0) >= 2:
            layers.append("multi_season")
    except (TypeError, ValueError):
        pass
    if (b or {}).get("box_sample"):
        layers.append("espn_box")
    if (b or {}).get("shot_history"):
        layers.append("shot_history")
    if str(line_source or "") == "consensus":
        layers.append("consensus_line")
    if (b or {}).get("board_matched"):
        layers.append("odds_board_3way")
    if (b or {}).get("xi_confirmed"):
        layers.append("xi_confirmed")
    if (b or {}).get("identity_confirmed"):
        layers.append("identity")
    if (b or {}).get("has_roles"):
        layers.append("roles")
    if ctx.get("opponent_env"):
        layers.append("opponent_env")
    if ctx.get("fixture_calendar"):
        layers.append("congestion")
    return sorted(layers)
