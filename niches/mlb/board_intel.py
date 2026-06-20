"""Human-readable MLB board intel — what we know and what bets follow.

Single responsibility: turn enrichment metadata + decisions into operator-facing
bullets for the live board and dashboard. No I/O beyond what callers pass in.
"""

from __future__ import annotations

from niches.mlb.labels import bet_type_label


def game_intel_bullets(game: dict, context: dict | None,
                       stored_signals: dict | None = None) -> list[str]:
    """What the system has gathered for this game (easy-scan bullets)."""
    bullets: list[str] = []
    state = (game or {}).get("state") or "scheduled"
    bullets.append(f"Game state: {str(state).upper()}")
    pk = game.get("game_pk")
    sig = (stored_signals or {}).get(str(pk)) if pk else None
    if sig and sig.get("lineup_confirmed"):
        bullets.append("Official lineup posted — scratch veto active")
    elif sig and sig.get("lineup"):
        bullets.append("Lineup card detected (awaiting confirmation)")
    ctx = context or {}
    api = ctx.get("mlb_stats_api")
    if api and pk and hasattr(api, "get_game_officials"):
        try:
            from niches.mlb.umpire_factors import fetch_home_plate_umpire, umpire_k_factor
            ump = fetch_home_plate_umpire(pk, ctx)
            if ump:
                k = umpire_k_factor(ump)
                bullets.append(f"Home-plate ump: {ump} (K zone ×{k:.2f})")
        except Exception:  # noqa: BLE001
            pass
    if game.get("probable_pitcher_home") or game.get("probable_pitcher_away"):
        home_p = game.get("probable_pitcher_home") or "TBD"
        away_p = game.get("probable_pitcher_away") or "TBD"
        bullets.append(f"Probables: {away_p} @ {home_p}")
    props = game.get("props") or []
    n_action = sum(1 for p in props if p.get("actionable"))
    if props:
        bullets.append(
            f"{len(props)} followed prop(s) · {n_action} actionable recommendation(s)")
    else:
        bullets.append("No followed props on this game yet")
    return bullets


def prop_opportunity_line(prop: dict) -> str:
    """One-line actionable prop statement for the operator."""
    player = prop.get("player") or "?"
    label = prop.get("label") or bet_type_label(prop.get("market_type"))
    direction = (prop.get("direction") or "").upper()
    line = prop.get("line")
    prob = prop.get("model_prob")
    parts = [player, label]
    if line is not None:
        parts.append(f"line {line}")
    if direction in ("YES", "NO"):
        parts.append(f"→ {direction}")
    if prob is not None:
        parts.append(f"({float(prob):.0%} model)")
    return " · ".join(parts)
