"""ESPN soccer adapter — the slate, the box, rosters, in one vocabulary.

Single responsibility: turn ESPN's soccer payloads (``soccer/eng.1``) into the
plain records the rest of the package reads — the same role
``niches/basketball/espn_data.py`` plays, league-parameterized through
``LeagueSpec`` so a second competition needs no new adapter.

Deliberately defensive about the box's column vocabulary: ESPN's soccer
statistics blocks are undocumented and their labels/keys vary by competition
and season, so the stat index accepts MANY aliases per stat and abstains for a
whole block when nothing matches, rather than misreading columns. Anything it
can't parse is None, and the settlement path falls back to the FPL API (which
the E0 probe verified carries goals/assists/saves/minutes per gameweek).
"""

from __future__ import annotations

import logging

from niches.soccer.league import LeagueSpec

log = logging.getLogger(__name__)

# Our box vocabulary → the label/key spellings ESPN has been seen to use.
# Compared case-insensitively after stripping; first match wins.
_ALIASES = {
    "sh": ("shots", "totalshots", "shotstotal", "sh", "totshots"),
    "sot": ("shotsontarget", "shotsontgt", "sot", "ontarget",
            "shotsongoal", "sog"),
    "goals": ("goals", "g", "totalgoals", "goalsscored"),
    "ast": ("assists", "a", "goalassists", "ast"),
    "saves": ("saves", "sv", "totalsaves", "goalkeepersaves"),
    "min": ("minutes", "min", "minutesplayed", "mins"),
    "fouls": ("foulscommitted", "fouls", "fc"),
    "passes": ("totalpasses", "passes", "passesattempted"),
    "tackles": ("totaltackles", "tackles", "tkl"),
}


def _norm(text) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


_LOOKUP = {_norm(alias): stat
           for stat, aliases in _ALIASES.items() for alias in aliases}


class SoccerData:
    """One competition's ESPN reads. ``source`` is the shared ESPNSource; the
    spec supplies the sport/league path segments."""

    def __init__(self, source, league: LeagueSpec) -> None:
        self._src = source
        self.league = league

    def _q(self, **kw) -> dict:
        return {"sport": self.league.espn_sport,
                "league": self.league.espn_league, **kw}

    # ------------------------------------------------------------- the slate
    def slate(self, date: str | None = None) -> list[dict]:
        """The competition's matches for a date (ESPN's YYYYMMDD), as the
        shared game-record shape every niche's slate window reads."""
        try:
            rows = self._src.get(self._q(kind="scoreboard", date=date)) or []
        except Exception:  # noqa: BLE001 — a dead feed ≠ a crash
            log.info("%s: scoreboard fetch failed", self.league.key)
            return []
        return [r for r in rows if r.get("record_type") == "game"]

    def game_status(self, game_id) -> str:
        for g in self.slate():
            if str(g.get("game_id")) == str(game_id):
                return str(g.get("status") or "")
        return ""

    # --------------------------------------------------------------- the box
    def box_player_lines(self, game_id) -> list[dict]:
        """Per-player settled stats for one match:
        ``{player, player_id, team_id, min, sh, sot, goals, ast, saves,
        starter}``. Empty when ESPN carries no per-player statistics for the
        match — the caller then falls back to the FPL read.

        Reads BOTH shapes ESPN uses, because soccer differs from the other
        sports: soccer summaries carry per-player stats under ``rosters`` as
        self-describing ``{name, abbreviation, displayValue}`` dicts, while
        basketball/baseball use ``boxscore.players`` with parallel
        labels/stats arrays. Whichever is present wins; neither → empty."""
        summary = self._summary(game_id)
        return (_lines_from_rosters(summary.get("rosters"))
                or _lines_from_boxscore(
                    (summary.get("boxscore") or {}).get("players")))

    def _summary(self, game_id) -> dict:
        try:
            raw = self._src.get(self._q(kind="summary", event=game_id))
        except Exception:  # noqa: BLE001
            log.info("%s: summary fetch failed for %s", self.league.key,
                     game_id)
            return {}
        if isinstance(raw, list):
            raw = raw[0] if raw else {}
        return raw if isinstance(raw, dict) else {}

    # ------------------------------------------------------------- the squad
    def roster(self, team_id) -> list[dict]:
        """``{player, player_id, position}`` for a club's squad."""
        try:
            raw = self._src.get(self._q(kind="roster", team_id=team_id))
        except Exception:  # noqa: BLE001
            return []
        if isinstance(raw, list):
            raw = raw[0] if raw else {}
        out: list[dict] = []
        for entry in (raw or {}).get("athletes") or []:
            for item in entry.get("items") or [entry]:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                out.append({
                    "player": item.get("displayName") or item.get("fullName"),
                    "player_id": _int(item.get("id")),
                    "position": ((item.get("position") or {})
                                 .get("abbreviation"))})
        return out


# --------------------------------------------------------------------- parsing

def _lines_from_rosters(rosters) -> list[dict]:
    """The SOCCER shape: ``rosters[].roster[]`` entries whose ``stats`` are
    self-describing dicts (``name`` / ``abbreviation`` / ``displayValue``), so
    each stat is matched by NAME — no column-index guessing at all."""
    out: list[dict] = []
    for block in rosters or []:
        team_id = ((block.get("team") or {}).get("id"))
        for ent in block.get("roster") or []:
            who = ent.get("athlete") or {}
            pid, name = _int(who.get("id")), who.get("displayName")
            if pid is None and not name:
                continue
            line = {"player": name, "player_id": pid, "team_id": _int(team_id),
                    "starter": bool(ent.get("starter")),
                    "position": (((ent.get("position") or who.get("position")
                                   or {}) or {}).get("abbreviation"))}
            for s in ent.get("stats") or []:
                if not isinstance(s, dict):
                    continue
                stat = None
                for spelling in (s.get("name"), s.get("abbreviation"),
                                 s.get("displayName")):
                    stat = _LOOKUP.get(_norm(spelling))
                    if stat:
                        break
                if stat and stat not in line:
                    line[stat] = _cell(s.get("value") if s.get("value")
                                       is not None else s.get("displayValue"))
            line["played"] = bool((line.get("min") or 0) > 0
                                  or line.get("starter"))
            out.append(line)
    return out


def _lines_from_boxscore(teams) -> list[dict]:
    """The parallel-array shape (basketball/baseball style), kept because
    ESPN's soccer payloads are undocumented and vary by competition."""
    out: list[dict] = []
    for block in teams or []:
        team_id = ((block.get("team") or {}).get("id"))
        for group in block.get("statistics") or []:
            idx = _stat_index(group.get("labels"), group.get("keys"))
            if not idx:
                continue                      # unknown vocabulary → abstain
            for ath in group.get("athletes") or []:
                line = _player_line(ath, idx, team_id)
                if line is not None:
                    out.append(line)
    return out


def _cell(value):
    """One self-describing stat's value as a float (handles '3', 3, '90'')."""
    return _stat_value([value], 0)


def _stat_index(labels, keys) -> dict:
    """``{our_stat: column_index}`` from a block's column vocabulary, trying
    the display labels then the camelCase keys. Empty when neither vocabulary
    matches — the caller abstains for the whole block rather than misreading
    columns."""
    idx: dict = {}
    for vocab in (labels, keys):
        for i, name in enumerate(vocab or []):
            stat = _LOOKUP.get(_norm(name))
            if stat is not None and stat not in idx:
                idx[stat] = i
    return idx


def _player_line(ath: dict, idx: dict, team_id) -> dict | None:
    who = ath.get("athlete") or {}
    pid = _int(who.get("id"))
    name = who.get("displayName") or who.get("shortName")
    if pid is None and not name:
        return None
    stats = ath.get("stats") or []
    line = {"player": name, "player_id": pid, "team_id": _int(team_id),
            "starter": bool(ath.get("starter")),
            "position": ((who.get("position") or {}).get("abbreviation"))}
    for stat, i in idx.items():
        line[stat] = _stat_value(stats, i)
    # A player with no minutes recorded didn't feature — mark it so the
    # settlement can void rather than score a fabricated zero.
    line["played"] = bool((line.get("min") or 0) > 0)
    return line


def _stat_value(stats: list, i):
    """One stat cell as a float. Plain numbers pass through; '3/5' or '3-5'
    reads as the first (made/completed) count; "90'" and '90:00' read as whole
    minutes. None for missing/unparseable — models abstain."""
    if i is None or i >= len(stats):
        return None
    raw = stats[i]
    if raw is None:
        return None
    # NB: an explicit None check, never truthiness — a real, meaningful ZERO
    # (0 shots, 0 assists) must read as 0.0, not as "missing".
    s = str(raw).strip().rstrip("'")
    if not s or s in ("--", "-"):
        return None
    if ":" in s:
        head, _, tail = s.partition(":")
        try:
            return round(float(head) + float(tail) / 60.0, 2)
        except (TypeError, ValueError):
            return None
    for sep in ("/", "-"):
        if sep in s[1:]:
            try:
                return float(s.split(sep)[0])
            except (TypeError, ValueError):
                return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None
