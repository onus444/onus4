"""Building the slate's identity registry — the I/O half of identity.

Single responsibility: fetch the ESPN rosters for the clubs playing today,
hand each one to the pure resolver alongside that club's FPL squad, and merge
the results into one registry for the scan. The matching rules live in
``identity``; this module only gathers the inputs and records the outcome.

Resolution is deliberately scoped to ONE CLUB at a time. A squad is the
natural boundary: it keeps two players who share a surname at different clubs
from ever competing for the same identity, and it makes an unresolved player
a question about a specific dressing room rather than about the whole league.

Every scan writes the measured join rate to ``{sport}_identity`` so the health
of this layer is observable rather than assumed — per CLAUDE.md RULE 1, a
fallback nobody can see is indistinguishable from a bug.
"""

from __future__ import annotations

import logging

from niches.soccer.identity import build_registry, coverage, merge

log = logging.getLogger(__name__)


def state_key(sport: str) -> str:
    return f"{sport}_identity"


def build_slate_registry(data, fpl_players, teams: dict, matches: list) -> dict:
    """One registry for every club on today's slate.

    ``fpl_players`` is the bootstrap player list, ``teams`` maps FPL team id →
    the team record, and ``matches`` are the slate records (which carry ESPN's
    team ids). A club whose roster can't be fetched simply contributes no
    resolutions — its players stay unresolved and therefore unpublished, which
    is the honest outcome rather than a guessed one."""
    by_team: dict = {}
    for p in fpl_players or []:
        by_team.setdefault(p.get("team_id"), []).append(p)

    registries, seen = [], set()
    for m in matches or []:
        for name_key, id_key in (("home_team", "home_team_id"),
                                 ("away_team", "away_team_id")):
            espn_team_id = (m or {}).get(id_key)
            fpl_team_id = _fpl_team_id(m.get(name_key), teams)
            if espn_team_id is None or fpl_team_id is None:
                continue
            if espn_team_id in seen:
                continue                  # a club can appear once per slate
            seen.add(espn_team_id)
            squad = by_team.get(fpl_team_id, [])
            roster = _roster(data, espn_team_id)
            reg = build_registry(squad, roster)
            if not roster:
                # A club whose roster we couldn't read must still APPEAR in
                # the report as unresolved. Skipping it would drop its players
                # silently, and a fallback nobody can see is indistinguishable
                # from a bug (CLAUDE.md RULE 1).
                log.info("epl identity: no ESPN roster for team %s — its %d "
                         "player(s) stay unresolved", espn_team_id, len(squad))
                for entry in reg["unresolved"]:
                    entry["reason"] = "ESPN roster unavailable for the club"
            registries.append(reg)
    return merge(registries)


def map_state_key(sport: str) -> str:
    return f"{sport}_identity_map"


def record_map(memory, sport: str, registry: dict) -> None:
    """Persist ESPN athlete id → FPL player id for the players we resolved.

    Settlement runs on its own pass, after the scan, and needs to turn an ESPN
    box line back into the player we published about. Without this it would
    have to fall back to matching names, so we save the confirmed answer while
    we have it. Keys are strings because this round-trips through JSON."""
    if memory is None:
        return
    pairs = {str(espn_id): fpl_id
             for espn_id, fpl_id in ((registry or {}).get("by_espn") or {}).items()
             if espn_id is not None}
    if not pairs:
        return
    try:
        stored = dict(memory.system.get_system_state(map_state_key(sport)) or {})
        stored.update(pairs)          # accumulate: yesterday's clubs still count
        memory.system.set_system_state(map_state_key(sport), stored)
    except Exception:  # noqa: BLE001
        log.info("%s: identity map write failed", sport)


def load_map(memory, sport: str) -> dict:
    """``{espn_id: fpl_id}`` with integer keys, or empty. Never raises."""
    if memory is None:
        return {}
    try:
        raw = memory.system.get_system_state(map_state_key(sport)) or {}
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for espn_id, fpl_id in (raw or {}).items():
        try:
            out[int(espn_id)] = fpl_id
        except (TypeError, ValueError):
            continue
    return out


def record_coverage(memory, sport: str, registry: dict) -> dict:
    """Persist the measured join rate. Returns it so the caller can log or
    report without a second read."""
    cov = coverage(registry)
    if memory is None:
        return cov
    try:
        memory.system.set_system_state(state_key(sport), cov)
    except Exception:  # noqa: BLE001 — reporting must never break a scan
        log.info("%s: identity coverage write failed", sport)
    return cov


def _fpl_team_id(espn_name, teams: dict):
    """Map an ESPN club name onto its FPL team id — the same normalized-name
    join ``squad`` uses for the club level."""
    key = _norm(espn_name)
    if not key:
        return None
    for tid, t in (teams or {}).items():
        for candidate in (t.get("name"), t.get("short_name")):
            c = _norm(candidate)
            if c and (c == key or c in key or key in c):
                return tid
    return None


def _roster(data, espn_team_id) -> list:
    try:
        return data.roster(espn_team_id) or []
    except Exception:  # noqa: BLE001 — a cold roster ≠ a dead scan
        log.info("epl identity: roster fetch failed for %s", espn_team_id)
        return []


def _norm(text) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())
