"""The per-stat opponent environment — what each club concedes, and produces.

Single responsibility: turn played-match box lines into per-club, per-stat
environment numbers. The WNBA lesson applied to soccer: never one blended
"defence" number — shots-on-target props price off SOT ALLOWED, goals off
goals allowed, and a keeper's workload off the opponent's SOT GENERATED.

Two lenses, one table, because soccer needs both directions:

  * ``allowed``   — what this club concedes per match, as a MULTIPLIER on a
                    league-average projection. An attacker facing them reads
                    this ( >1 = a generous defence ).
  * ``generated`` — what this club produces per match, as a raw PER-MATCH
                    rate. The keeper facing them reads this — it is what
                    replaces the flat 4.5-shots-on-target assumption every
                    keeper used to get.

Shape of the work: a small ACCUMULATOR (``record_match``) folds one finished
match into a durable store, and a pure BUILD (``build_team_env``) turns that
store into today's table. Splitting it that way is what makes the table free:
the boxes are already fetched for settlement, so nothing extra is requested.

Discipline, same as every other learned table in the engine: a club's numbers
shrink toward the league average until it has a real sample, and multipliers
are clamped. A cold store (no matches played — matchday 1) builds an empty
table, so every factor stays 1.0 and the model behaves exactly as it did
before, which is the honest outcome rather than a regression.

Pure functions over box rows and a plain dict. No I/O — the caller owns the
fetching and the persistence.
"""

from __future__ import annotations

# The stats we build an environment for, in our box vocabulary.
STATS = ("sh", "sot", "goals")
# Matches a club needs before its own rate is fully trusted; below this the
# estimate shrinks toward the league average (5 ≈ enough to mean something,
# and a full EPL season is only 38).
FULL_TRUST_MATCHES = 5.0
# Multipliers are a nudge, never a takeover.
MIN_FACTOR, MAX_FACTOR = 0.75, 1.30
# A league-typical fallback when there is no sample at all, so a keeper's
# workload has an honest number on day one. (~10.5 shots, 4.5 on target.)
LEAGUE_DEFAULT = {"sh": 10.5, "sot": 4.5, "goals": 1.4}


def empty_store() -> dict:
    """A cold store — no clubs, no matches recorded."""
    return {"clubs": {}, "seen": []}


def record_match(store: dict | None, game: dict, lines) -> dict:
    """Fold ONE finished match into the store, returning the updated store.

    ``game`` is the slate record (``game_id``, ``home_team``/``away_team`` and
    their ESPN ids); ``lines`` are that match's per-player box rows. Idempotent
    by ``game_id`` — recording the same match twice is a no-op, which is what
    lets the caller re-scan a day's finals without double-counting.

    Returns the store unchanged when the match can't be parsed into two sides,
    so an unreadable box teaches nothing rather than something wrong."""
    cur = _store(store)
    gid = str((game or {}).get("game_id") or "")
    if not gid or gid in cur["seen"]:
        return cur
    sides = _sides(lines, game)
    if len(sides) != 2:
        return cur

    clubs = dict(cur["clubs"])
    for club, totals in sides.items():
        other = sides[next(k for k in sides if k != club)]
        rec = _club(clubs.get(club))
        rec["matches"] += 1
        for stat in STATS:
            mine, theirs = totals.get(stat), other.get(stat)
            # A stat counts for this match only when BOTH sides reported it.
            # ESPN omits columns; recording a gap as a real zero would read as
            # "this club allows nothing", which is a verdict we didn't earn.
            if mine is None or theirs is None:
                continue
            rec["for"][stat] += mine
            rec["against"][stat] += theirs
            rec["n"][stat] += 1
        clubs[club] = rec
    return {"clubs": clubs, "seen": [*cur["seen"], gid]}


def build_team_env(store: dict | None) -> dict:
    """``{club_key: {"allowed": {stat: factor}, "generated": {stat: rate},
    "matches": n}}`` from the accumulated store. Empty store → empty table,
    and every factor then reads neutral."""
    clubs = _store(store)["clubs"]
    if not clubs:
        return {}
    avg = _league_average(clubs)

    out: dict = {}
    for club, raw in clubs.items():
        rec = _club(raw)
        allowed, generated = {}, {}
        for stat in STATS:
            # Per-STAT sample: a club with six matches but only two that
            # reported shots is thin on shots, whatever its match count says.
            n = float(rec["n"].get(stat) or 0)
            if n <= 0:
                continue                   # never observed → no opinion at all
            w = max(0.0, min(1.0, n / FULL_TRUST_MATCHES))
            league_avg = avg.get(stat) or LEAGUE_DEFAULT[stat]
            conceded = rec["against"].get(stat, 0.0) / n
            scored = rec["for"].get(stat, 0.0) / n
            # Allowed → a multiplier vs the league, shrunk by sample size.
            ratio = conceded / league_avg if league_avg else 1.0
            allowed[stat] = clamp(w * ratio + (1.0 - w) * 1.0)
            # Generated → a raw per-match rate, shrunk toward the league.
            generated[stat] = round(w * scored + (1.0 - w) * league_avg, 3)
        if allowed:
            out[club] = {"allowed": allowed, "generated": generated,
                         "matches": rec["matches"]}
    return out


def allowed_factor(env: dict | None, club_key, stat: str) -> float:
    """The multiplier an attacker facing ``club_key`` gets for ``stat``.
    1.0 when the table is cold or the club is unknown — never invented."""
    f = _lens(env, club_key, "allowed").get(stat)
    try:
        return clamp(float(f)) if f is not None else 1.0
    except (TypeError, ValueError):
        return 1.0


def generated_per_match(env: dict | None, club_key, stat: str) -> float | None:
    """How much of ``stat`` ``club_key`` produces per match — what the KEEPER
    facing them will have to deal with.

    **None when we have no sample for that club.** It would be easy to return
    the league-typical number here, and that is exactly what the old flat 4.5
    did: it asserts a specific workload for a named keeper on the strength of
    nothing. The league constant survives only as a SHRINK TARGET inside
    ``build_team_env``, where it pulls a thin sample toward the middle — never
    as a substitute for having no sample (CLAUDE.md RULE 1)."""
    v = _lens(env, club_key, "generated").get(stat)
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def matches_recorded(store: dict | None) -> int:
    """How many matches the store has folded in — the warmth number the probe
    and the data audit report."""
    return len(_store(store)["seen"])


def clamp(f: float) -> float:
    return round(max(MIN_FACTOR, min(MAX_FACTOR, float(f))), 4)


# --------------------------------------------------------------------- internals

def _lens(env, club_key, side: str) -> dict:
    """One club's ``allowed``/``generated`` map, or an empty one. The table
    round-trips through system_state, so anything malformed in there must
    degrade to 'no opinion' rather than raise mid-scan."""
    if not isinstance(env, dict):
        return {}
    entry = env.get(_norm(club_key))
    if not isinstance(entry, dict):
        return {}
    lens = entry.get(side)
    return lens if isinstance(lens, dict) else {}


def _sides(lines, game: dict) -> dict:
    """Per-club stat totals for one match, keyed by normalized club name, as
    ``{stat: total | None}`` — None meaning the box carried no such column for
    that side, which is a GAP rather than a zero.

    Players carry an ESPN ``team_id``; the slate record carries both ids AND
    both names, so the two are joined exactly — no guessing which side is
    home. Empty when either side is missing from the box."""
    home_id, away_id = _int(game.get("home_team_id")), \
        _int(game.get("away_team_id"))
    names = {home_id: _norm(game.get("home_team")),
             away_id: _norm(game.get("away_team"))}
    if home_id is None or away_id is None or not all(names.values()):
        return {}

    by_club: dict = {}
    for ln in lines or []:
        club = names.get(_int(ln.get("team_id")))
        if not club:
            continue
        totals = by_club.setdefault(club, {stat: None for stat in STATS})
        for stat in STATS:
            v = ln.get(stat)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                totals[stat] = (totals[stat] or 0.0) + float(v)
    return by_club if len(by_club) == 2 else {}


def _league_average(clubs: dict) -> dict:
    """Per-match league average for each stat, over every club-match that
    actually REPORTED it. Falls back to the league-typical constant when a
    stat never appeared at all."""
    avg = {}
    for stat in STATS:
        total, n = 0.0, 0.0
        for raw in clubs.values():
            rec = _club(raw)
            total += rec["for"].get(stat, 0.0)
            n += float(rec["n"].get(stat) or 0)
        avg[stat] = (total / n) if n and total else LEAGUE_DEFAULT[stat]
    return avg


def _store(store: dict | None) -> dict:
    s = store if isinstance(store, dict) else {}
    clubs = s.get("clubs")
    seen = s.get("seen")
    return {"clubs": dict(clubs) if isinstance(clubs, dict) else {},
            "seen": [str(g) for g in seen] if isinstance(seen, list) else []}


def _club(rec) -> dict:
    """One club's tally, defensively normalized. ``n`` is the PER-STAT match
    count — how many matches actually reported that column — which is what
    keeps a missing column from reading as a real zero."""
    r = rec if isinstance(rec, dict) else {}
    lens = {side: (r.get(side) if isinstance(r.get(side), dict) else {})
            for side in ("for", "against", "n")}
    return {"for": {stat: _num(lens["for"].get(stat)) for stat in STATS},
            "against": {stat: _num(lens["against"].get(stat))
                        for stat in STATS},
            "n": {stat: int(_num(lens["n"].get(stat))) for stat in STATS},
            "matches": int(_num(r.get("matches")))}


def _num(v) -> float:
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _norm(name) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())
