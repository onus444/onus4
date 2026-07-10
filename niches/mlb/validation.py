"""MLB prop validation stamps — player / team / game alignment at predict time.

Single responsibility: after enrichment, produce a compact validation patch the
models stamp into prediction features and the auditor re-checks post-hoc, plus
the pure publish-gate verdicts (``angle_publishable`` / ``prop_type_offered``)
the niche applies at its single publication choke point. Keeps integrity logic
out of the Poisson models and out of the audit package.
"""

from __future__ import annotations

from niches.mlb.labels import ODDS_API_MARKET_KEYS, PITCHER_PROP_TYPES


def build_validation_patch(game: dict | None, meta: dict, slate) -> dict:
    """``validation_ok``, ``validation_flags``, ``enrichment_present``, and
    alignment fields for audit + dashboard. Never raises."""
    flags: list[str] = []
    pk = meta.get("matched_game_pk") or ((game or {}).get("game_id"))
    if not pk:
        flags.append("no_matched_game")
    if not meta.get("subject_player_id"):
        flags.append("unresolved_player_id")
    if meta.get("player_scratched"):
        flags.append(f"scratched:{meta.get('scratch_reason') or 'unknown'}")
    market_type = meta.get("market_type")
    if market_type not in PITCHER_PROP_TYPES:
        if meta.get("lineup_confirmed") is False and pk:
            flags.append("lineup_not_confirmed")
        if meta.get("lineup_confirmed") and not meta.get("expected_pa"):
            flags.append("lineup_missing_pa")
    else:
        if meta.get("lineup_confirmed") and meta.get("player_scratched"):
            flags.append("pitcher_not_listed_starter")
    if game and slate:
        try:
            state = slate.game_state(game)
            if state not in ("pregame", "live"):
                flags.append(f"game_not_actionable:{state}")
        except Exception:  # noqa: BLE001
            pass
    present = _enrichment_layers(meta)
    # Only the layers that actually feed THIS subject's model are "critical", so
    # the wishlist flags real gaps: workload (expected IP) and umpire are pitcher
    # signals — demanding them of a batter prop is a false alarm.
    critical = {"lineup", "platoon", "rolling", "statcast"}
    if market_type == "player_pitcher_outs":
        # Outs is a pure workload/leash call — statcast (CSW%) and umpire (zone)
        # are strikeout-specific and don't drive how long a starter is left in.
        critical = {"workload"}
    elif market_type in PITCHER_PROP_TYPES:
        critical = {"workload", "rolling", "statcast", "umpire"}
    elif market_type in ("player_stolen_bases", "player_walks"):
        # Speed / plate-discipline props: only lineup presence matters —
        # contact-quality layers (platoon/rolling/statcast) don't drive them.
        critical = {"lineup"}
    missing = sorted(critical - set(present))
    if missing and pk:
        flags.append(f"thin_enrichment:{','.join(missing)}")
    return {
        "matched_game_pk": pk,
        "subject_player_id": meta.get("subject_player_id"),
        "subject_player_team_id": meta.get("subject_player_team_id"),
        # Carry the resolved game association so the stamp is self-contained for
        # the auditor (off-slate detection) and so the orchestrator can persist
        # it back onto followed-market metadata (the reprice loop reads
        # home_team_id for weather, matched_game_pk for the game lookup).
        "home_team_id": meta.get("home_team_id"),
        "away_team_id": meta.get("away_team_id"),
        "opponent_team_id": meta.get("opponent_team_id"),
        "game_datetime": meta.get("game_datetime")
        or meta.get("resolved_game_datetime"),
        "game_state_at_predict": _game_state(game, slate),
        "lineup_confirmed": meta.get("lineup_confirmed"),
        "enrichment_present": present,
        "validation_flags": flags,
        "validation_ok": len(flags) == 0,
    }


# The publish gate's split of the validation vocabulary: a DISQUALIFYING flag is
# a correctness failure (wrong game, unknown player, a subject who isn't playing,
# a game that's already over) — an angle carrying one must never reach a public
# surface. Everything else (thin_enrichment, lineup_not_confirmed, ...) is
# ADVISORY: real, but it downgrades confidence rather than suppressing the angle.
_DISQUALIFYING_FLAGS = frozenset({
    "no_matched_game",
    "unresolved_player_id",
    "pitcher_not_listed_starter",
    "game_not_actionable:final",
})
_DISQUALIFYING_PREFIXES = ("scratched:",)


def angle_publishable(patch: dict | None) -> tuple[bool, str | None]:
    """The hard pre-publish verdict for one angle: ``(True, None)`` when no
    disqualifying validation flag is present, else ``(False, flag)`` naming the
    first correctness failure. Pure — reads only the stamped
    ``validation_flags``; the niche applies it at the publication choke point."""
    for flag in (patch or {}).get("validation_flags") or []:
        f = str(flag)
        if f in _DISQUALIFYING_FLAGS or f.startswith(_DISQUALIFYING_PREFIXES):
            return False, f
    return True, None


def prop_type_offered(market_type: str | None, offered_markets) -> bool:
    """Whether an angle's ``market_type`` maps to a prop the tracked books
    actually list — the check that kills 'an angle for a bet nobody can place'.
    ``offered_markets`` is the set of Odds-API market keys the books are known
    to offer (the configured request set plus the curated known-offered list).
    A type with no Odds-API name at all is never offered."""
    key = ODDS_API_MARKET_KEYS.get(str(market_type or ""))
    if not key:
        return False
    return key in set(offered_markets or ())


def _enrichment_layers(meta: dict) -> list[str]:
    layers: list[str] = []
    if meta.get("lineup_fingerprint") or meta.get("expected_pa"):
        layers.append("lineup")
    if meta.get("expected_ip") is not None or meta.get("workload_starts"):
        layers.append("workload")
    if meta.get("platoon_factor") is not None:
        layers.append("platoon")
    if any(meta.get(k) for k in ("rolling_k9", "rolling_hr_rate",
                                 "rolling_hit_rate", "rolling_tb_rate")):
        layers.append("rolling")
    if any(meta.get(k) for k in ("statcast_k_factor", "statcast_hr_factor",
                                 "statcast_hits_factor", "statcast_tb_factor")):
        layers.append("statcast")
    if meta.get("home_plate_umpire"):
        layers.append("umpire")
    return layers


def _game_state(game, slate) -> str | None:
    if not game or slate is None:
        return None
    try:
        return slate.game_state(game)
    except Exception:  # noqa: BLE001
        return None
