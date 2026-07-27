"""Player identity — deciding, with evidence, WHICH REAL PERSON a row is.

Single responsibility: resolve one club's FPL player records against the same
club's ESPN roster, producing a registry that maps each player to a single
confirmed pair of ids. Nothing else. No rates, no props, no I/O.

Why this is its own layer, and a hard gate rather than a helper:

Soccer's two feeds do not share an id space. FPL numbers its players 1..~563;
ESPN's athlete ids are six digits (Hermansen is 281564, Fabianski 77403). A
lookup that compares one to the other cannot legitimately match — and if the
numbers ever collide it silently returns THE WRONG PERSON. So the two sides
have to be joined deliberately, by name, and the join has to be checked rather
than assumed.

Names are the hard part in this sport. FPL stores 'first_name second_name'
(often the full legal name: "Gabriel Teodoro Martinelli Silva") while ESPN
shows the popular name ("Gabriel Martinelli"). Accents, hyphens, particles
("de", "van"), suffixes (Kroupi.Jr) and reversed orders are all normal.

The policy this module enforces, per RULE 1 in CLAUDE.md:

    An unresolved player is NOT a player. He gets no angle and no grade.

We would rather publish nothing about someone than publish a confident number
attached to the wrong name. Every resolution therefore carries the RULE that
produced it, so a match is auditable rather than magic, and everything that
failed to resolve is reported by name instead of being quietly dropped.
"""

from __future__ import annotations

import unicodedata

# How a match was made, strongest first. Ambiguous candidates are never
# resolved: two players who both plausibly match are BOTH left unresolved.
EXACT = "exact"                 # full normalized names are identical
LAST_FIRST = "last_first"       # surname + first initial agree, uniquely
SUBSET = "subset"               # one name's words contain the other's, uniquely
RULES = (EXACT, LAST_FIRST, SUBSET)

# Name particles that carry no distinguishing information and are dropped
# before comparison ("Virgil van Dijk" / "Virgil Dijk").
_PARTICLES = frozenset({
    "de", "del", "della", "di", "da", "das", "dos", "du", "van", "von",
    "der", "den", "ter", "the", "la", "le", "el", "al", "bin", "ibn",
    "jr", "junior", "sr", "senior", "ii", "iii",
})


def canonical(name) -> str:
    """A name reduced to what is actually comparable: accents folded, case and
    punctuation dropped, particles and suffixes removed.

    'Kroupi.Jr' -> 'kroupi'; 'Buendía' -> 'buendia'; 'van Dijk' -> 'dijk'."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    # Apostrophes join, they don't separate: "N'Golo" is one word, not two.
    text = text.replace("'", "").replace("’", "")
    cleaned = "".join(c if c.isalnum() else " " for c in text)
    words = [w for w in cleaned.split() if w and w not in _PARTICLES]
    return " ".join(words)


def name_words(name) -> tuple:
    return tuple(canonical(name).split())


def build_registry(fpl_players, espn_players) -> dict:
    """Resolve one club's squad. Returns::

        {"resolved":   {fpl_id: {espn_id, fpl_id, name, espn_name, rule}},
         "by_espn":    {espn_id: fpl_id},
         "unresolved": [{"fpl_id", "name", "reason"}, ...],
         "n_fpl": int, "n_espn": int}

    Both inputs are plain records: FPL rows carry ``player_id``/``player``
    (and usually ``web_name``), ESPN rows carry ``player_id``/``player``.

    The rules are applied in order of strength, and each is applied only when
    it identifies exactly ONE candidate on each side. An ambiguous name leaves
    the player unresolved on purpose — a coin flip between two real people is
    the worst possible outcome."""
    fpl = [p for p in fpl_players or [] if p.get("player_id") is not None]
    espn = [p for p in espn_players or [] if p.get("player_id") is not None]

    resolved: dict = {}
    taken: set = set()                 # espn ids already claimed
    remaining = list(fpl)

    for rule in RULES:
        pool = [e for e in espn if e.get("player_id") not in taken]
        still: list = []
        for p in remaining:
            match = _unique_match(p, pool, remaining, rule)
            if match is None:
                still.append(p)
                continue
            eid = match.get("player_id")
            resolved[p["player_id"]] = {
                "fpl_id": p["player_id"], "espn_id": eid,
                "name": _display(p), "espn_name": match.get("player"),
                "rule": rule}
            taken.add(eid)
            pool = [e for e in pool if e.get("player_id") != eid]
        remaining = still

    return {
        "resolved": resolved,
        "by_espn": {v["espn_id"]: k for k, v in resolved.items()},
        "unresolved": [{"fpl_id": p["player_id"], "name": _display(p),
                        "reason": _reason(p, espn)} for p in remaining],
        "n_fpl": len(fpl), "n_espn": len(espn),
    }


def is_resolved(registry: dict | None, fpl_id) -> bool:
    """The gate. Every publish path asks this before pricing a player."""
    return fpl_id in ((registry or {}).get("resolved") or {})


def espn_id_for(registry: dict | None, fpl_id):
    entry = ((registry or {}).get("resolved") or {}).get(fpl_id)
    return entry.get("espn_id") if entry else None


def fpl_id_for(registry: dict | None, espn_id):
    """The reverse direction — what settlement needs to turn an ESPN box line
    back into the player we published about."""
    return ((registry or {}).get("by_espn") or {}).get(espn_id)


def merge(registries) -> dict:
    """Combine per-club registries into one for the whole slate. Clubs are
    resolved independently (a squad is the natural scope — it keeps two
    same-named players at different clubs from ever competing), then merged."""
    out = {"resolved": {}, "by_espn": {}, "unresolved": [],
           "n_fpl": 0, "n_espn": 0}
    for reg in registries or []:
        if not isinstance(reg, dict):
            continue
        out["resolved"].update(reg.get("resolved") or {})
        out["by_espn"].update(reg.get("by_espn") or {})
        out["unresolved"].extend(reg.get("unresolved") or [])
        out["n_fpl"] += int(reg.get("n_fpl") or 0)
        out["n_espn"] += int(reg.get("n_espn") or 0)
    return out


def coverage(registry: dict | None) -> dict:
    """The measured join rate — reported, never assumed. This is what tells us
    whether the identity layer is healthy, and it is what the data audit and
    the probe both read."""
    reg = registry or {}
    n = int(reg.get("n_fpl") or 0)
    matched = len(reg.get("resolved") or {})
    by_rule: dict = {}
    for entry in (reg.get("resolved") or {}).values():
        by_rule[entry.get("rule")] = by_rule.get(entry.get("rule"), 0) + 1
    return {"n_fpl": n, "n_espn": int(reg.get("n_espn") or 0),
            "resolved": matched,
            "unresolved": len(reg.get("unresolved") or []),
            "rate": round(matched / n, 4) if n else None,
            "by_rule": by_rule}


# --------------------------------------------------------------------- rules

def _unique_match(player: dict, pool: list, contenders: list, rule: str):
    """The one ESPN record this FPL player matches under ``rule``, or None.

    Uniqueness is required in BOTH directions: this player must match exactly
    one ESPN record, AND that record must match exactly one of the FPL players
    still looking for an identity. One-way uniqueness would happily pair the
    only Silva on our list with the only Silva on theirs even when they are
    different men — the bidirectional check is what closes that."""
    hits = [e for e in pool if _matches(player, e, rule)]
    if len(hits) != 1:
        return None
    back = [p for p in contenders if _matches(p, hits[0], rule)]
    return hits[0] if len(back) == 1 else None


def _matches(p: dict, e: dict, rule: str) -> bool:
    a, b = _candidate_words(p), name_words(e.get("player"))
    if not b:
        return False
    if rule == EXACT:
        return any(w == b for w in a)
    if rule == LAST_FIRST:
        # Surname plus first initial — the join that survives a full legal
        # name on one side and a popular name on the other.
        return any(len(w) >= 2 and len(b) >= 2
                   and w[-1] == b[-1] and w[0][:1] == b[0][:1]
                   for w in a)
    if rule == SUBSET:
        # Every word of the shorter name appears in the longer one, and they
        # agree on the surname. A lone surname IS allowed here (FPL's
        # web_name is often just 'Martinelli') because the bidirectional
        # uniqueness check above is what keeps it from claiming a namesake.
        for w in a:
            if not w or w[-1] != b[-1]:
                continue
            short, long_ = (set(w), set(b)) if len(w) <= len(b) \
                else (set(b), set(w))
            if short and short <= long_:
                return True
    return False


def _candidate_words(p: dict) -> tuple:
    """Every spelling FPL gives us for one player, as word tuples. FPL's
    ``web_name`` is the popular name ('Martinelli', 'Kroupi.Jr') and is often
    the one that matches ESPN, so it is tried alongside the full name."""
    out = []
    for key in ("player", "web_name"):
        words = name_words(p.get(key))
        if words and words not in out:
            out.append(words)
    return tuple(out)


def _display(p: dict) -> str:
    return str(p.get("player") or p.get("web_name") or "")


def _reason(p: dict, espn: list) -> str:
    """Why this player didn't resolve — the difference between 'ESPN has no
    such person' and 'the name was ambiguous' decides how we'd fix it."""
    for rule in RULES:
        if len([e for e in espn if _matches(p, e, rule)]) > 1:
            return f"ambiguous under {rule}"
    if any(_matches(p, e, rule) for rule in RULES for e in espn):
        return "candidate was claimed by a closer match"
    return "no candidate on the ESPN roster"
