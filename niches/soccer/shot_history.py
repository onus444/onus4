"""Per-player shot history — the one thing FPL never tells us.

Single responsibility: fold a finished match's box lines into a running,
per-player tally of shots and shots on target, and turn that tally into the
current-season raw material the models price from. Pure — rows in, numbers
out. The fetching belongs to ``match_harvest``.

Why it exists. FPL publishes expected goals, assists, minutes and saves, but
no shot counts at all. That left two of the five props with nothing real
about the player behind them, and since a positional average is not an
acceptable substitute (CLAUDE.md RULE 1) they simply abstain. ESPN's match
boxes DO carry per-player shots — the probe confirmed 29 shots and 12 on
target across 40 players in a real match — so the data exists and was only
being thrown away.

THE DENOMINATOR RULE, which is the whole reason this module keeps its own
match count. Shots come from ESPN; minutes come from FPL. If the tally starts
in gameweek 8 and is divided by a full season's FPL minutes, it reads as HALF
the player's true rate — a silent, systematic bias toward the under, and the
obvious way to get this wrong. So the store counts the matches IT actually
observed him play, and the rate is computed over exactly those.

Keyed by ESPN athlete id, because that is what a box line carries. The squad
entry holds the CONFIRMED id for the same person (see ``identity``), so the
join is exact rather than another name match.
"""

from __future__ import annotations

# Our box vocabulary → the per-90 stat key the models ask for.
STAT_KEYS = {"sh": "shots", "sot": "shots_on_target"}
# Matches a player must have been observed in before his shot rate is offered.
# One big night is not a rate; three is the same floor basketball uses.
MIN_MATCHES = 3


def empty_store() -> dict:
    return {"players": {}, "seen": []}


def record_match(store: dict | None, game: dict, lines) -> dict:
    """Fold ONE finished match into the store, returning the updated store.

    Idempotent by match id, so re-scanning a day's finals costs nothing and
    can never double-count. Only players who actually FEATURED are counted —
    an unused substitute's 0 shots is not evidence about his shooting."""
    cur = _store(store)
    gid = str((game or {}).get("game_id") or "")
    if not gid or gid in cur["seen"]:
        return cur

    players = dict(cur["players"])
    touched = False
    for line in lines or []:
        pid = _int(line.get("player_id"))
        if pid is None or not line.get("played"):
            continue
        rec = _player(players.get(str(pid)))
        rec["matches"] += 1
        for box_key in STAT_KEYS:
            value = line.get(box_key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                rec[box_key] += float(value)
                rec[f"n_{box_key}"] += 1
        players[str(pid)] = rec
        touched = True
    if not touched:
        return cur                       # an unreadable box teaches nothing
    return {"players": players, "seen": [*cur["seen"], gid]}


def shot_rates(store: dict | None, espn_player_id,
               avg_minutes_per_match) -> tuple[dict, float | None]:
    """``(current_totals, current_minutes)`` for one player, or ``({}, None)``
    when we haven't observed him enough to say anything.

    The minutes returned are **the minutes of the matches this store actually
    saw** — observed matches × his average minutes per appearance — not his
    season total. That is what keeps the numerator and denominator over the
    same games."""
    rec = _player((_store(store)["players"] or {}).get(str(_int(espn_player_id))))
    if rec["matches"] < MIN_MATCHES:
        return {}, None
    per_match = _num(avg_minutes_per_match)
    if per_match is None or per_match <= 0:
        return {}, None

    totals: dict = {}
    for box_key, stat in STAT_KEYS.items():
        # A stat is offered only if the boxes actually reported it, and its
        # observed-match count is what pairs with it.
        if rec[f"n_{box_key}"] >= MIN_MATCHES:
            totals[stat] = round(rec[box_key], 3)
    if not totals:
        return {}, None
    return totals, round(rec["matches"] * per_match, 2)


def matches_recorded(store: dict | None) -> int:
    return len(_store(store)["seen"])


def players_covered(store: dict | None) -> int:
    """How many players have cleared the floor — the warmth number the probe
    and the data audit read."""
    return sum(1 for rec in _store(store)["players"].values()
               if _player(rec)["matches"] >= MIN_MATCHES)


# --------------------------------------------------------------------- internals

def _store(store: dict | None) -> dict:
    s = store if isinstance(store, dict) else {}
    players, seen = s.get("players"), s.get("seen")
    return {"players": dict(players) if isinstance(players, dict) else {},
            "seen": [str(g) for g in seen] if isinstance(seen, list) else []}


def _player(rec) -> dict:
    r = rec if isinstance(rec, dict) else {}
    out = {"matches": int(_num(r.get("matches")) or 0)}
    for box_key in STAT_KEYS:
        out[box_key] = _num(r.get(box_key)) or 0.0
        out[f"n_{box_key}"] = int(_num(r.get(f"n_{box_key}")) or 0)
    return out


def _num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
