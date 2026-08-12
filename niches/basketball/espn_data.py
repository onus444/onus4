"""Basketball's ESPN data access — slate, box lines, rosters, game logs, injuries.

Single responsibility: turn the ESPN source's raw basketball payloads into the
plain records the rest of the package consumes. The source stays a dumb pipe
(cache + throttle); every basketball-shaped parse lives HERE, defensively —
ESPN's endpoints are undocumented, so a schema drift degrades a method to
empty/None (models then abstain), never a crash. League-parameterized via
``LeagueSpec`` so the NBA reuses it verbatim.

The stat vocabulary this package speaks: ``min`` (minutes), ``pts``, ``reb``,
``ast``, ``tpm`` (three-pointers made) — the five Chalkboard-style props plus
their driver (minutes).
"""

from __future__ import annotations

import logging

from niches.basketball.league import LeagueSpec

log = logging.getLogger(__name__)

# Box-score / game-log column labels → our stat keys. ESPN labels are stable
# ("MIN", "3PT", "REB", "AST", "PTS"); names (camelCase keys) are the fallback
# vocabulary some payloads carry instead.
_LABEL_TO_STAT = {"MIN": "min", "PTS": "pts", "REB": "reb", "AST": "ast",
                  "3PT": "tpm"}
_NAME_TO_STAT = {"minutes": "min", "points": "pts", "rebounds": "reb",
                 "totalRebounds": "reb", "assists": "ast",
                 "threePointFieldGoalsMade": "tpm",
                 "threePointFieldGoalsMade-threePointFieldGoalsAttempted": "tpm",
                 "3PT": "tpm"}


class BasketballData:
    """ESPN-backed basketball data for one league. All methods degrade to
    empty/None rather than raising."""

    def __init__(self, source, league: LeagueSpec) -> None:
        self._src = source
        self.league = league
        # Why the last slate fetch returned nothing, when it FAILED rather than
        # legitimately finding no games. A refused feed and a real off-day are
        # both "zero games" to a caller; only this tells them apart, so the
        # board can say "source down" instead of inventing a quiet rest day.
        self.last_slate_error: str | None = None

    # ------------------------------------------------------------- slate
    def slate(self, date: str | None = None) -> list[dict]:
        """The day's games as the source's normalized game records
        (game_id/teams/ids/datetime/status). Empty on failure."""
        if self._src is None:
            self.last_slate_error = "no data source configured"
            return []
        q = {"kind": "scoreboard", "sport": self.league.espn_sport,
             "league": self.league.espn_league}
        if date:
            q["date"] = date
        try:
            rows = self._src.get(q)
        except Exception as exc:  # noqa: BLE001 — a dead feed ≠ a crash
            # LOUD: a fetch failure is a broken slate, not an empty one. Logged
            # at warning and recorded so the board can show it (a silent [] here
            # is indistinguishable from a genuine off-day — the exact bug that
            # hid a 403 behind "no games today").
            self.last_slate_error = f"{type(exc).__name__}: {exc}"
            log.warning("%s: slate fetch FAILED (%s) — board will show a source "
                        "error, not an empty slate", self.league.key, exc)
            return []
        self.last_slate_error = None
        return [r for r in rows if r.get("record_type") == "game"]

    # ---------------------------------------------------------- box lines
    def box_player_lines(self, game_id) -> list[dict]:
        """Every player's stat line from one game's summary box score:
        ``{player_id, player, team_id, starter, dnp, min, pts, reb, ast, tpm}``
        (stat values float or None). Empty until ESPN posts the box. This is
        BOTH the settlement read (finals) and the live line."""
        payload = self._summary(game_id)
        out: list[dict] = []
        for team_block in ((payload.get("boxscore") or {}).get("players")
                           or []):
            team_id = ((team_block.get("team") or {}).get("id"))
            for group in team_block.get("statistics") or []:
                idx = _stat_index(group.get("labels"), group.get("names")
                                  or group.get("keys"))
                if not idx:
                    continue
                for ath in group.get("athletes") or []:
                    a = ath.get("athlete") or {}
                    stats = ath.get("stats") or []
                    line = {"player_id": _int(a.get("id")),
                            "player": a.get("displayName") or a.get("shortName"),
                            "team_id": _int(team_id),
                            "starter": bool(ath.get("starter")),
                            "dnp": bool(ath.get("didNotPlay"))}
                    for stat, i in idx.items():
                        line[stat] = _stat_value(stats, i)
                    if line["player"]:
                        out.append(line)
        return out

    def box_team_totals(self, game_id) -> dict:
        """Per-team totals for one game, summed from the player lines the box
        parser already proves out: ``{team_id: {"pts","reb","ast","fg3m"}}``.
        Empty until the box posts. Feeds the per-stat environment's ESPN
        fallback (allowed-to-A = B's totals) without a second ESPN shape."""
        totals: dict = {}
        for ln in self.box_player_lines(game_id):
            tid = ln.get("team_id")
            if tid is None:
                continue
            slot = totals.setdefault(tid, {"pts": 0.0, "reb": 0.0,
                                           "ast": 0.0, "fg3m": 0.0})
            for src_key, dst_key in (("pts", "pts"), ("reb", "reb"),
                                     ("ast", "ast"), ("tpm", "fg3m")):
                v = ln.get(src_key)
                if v is not None:
                    slot[dst_key] += float(v)
        return totals

    def game_status(self, game_id) -> str:
        """The summary's status name ('STATUS_FINAL', ...), '' when unknown."""
        payload = self._summary(game_id)
        comp = ((payload.get("header") or {}).get("competitions") or [{}])[0]
        return str((((comp or {}).get("status") or {}).get("type") or {})
                   .get("name") or "")

    # -------------------------------------------------------------- roster
    def roster(self, team_id) -> list[dict]:
        """One team's roster: ``{player_id, player, position, status}``.
        Tolerates ESPN's flat and grouped athlete shapes."""
        if self._src is None or not team_id:
            return []
        try:
            payload = self._src.get_team_roster(
                team_id, sport=self.league.espn_sport,
                league=self.league.espn_league)
        except Exception as exc:  # noqa: BLE001
            log.info("basketball: roster %s failed: %s", team_id, exc)
            return []
        out: list[dict] = []
        for entry in payload.get("athletes") or []:
            # Grouped shape: {position: ..., items: [...]}; flat: the athlete.
            items = entry.get("items") if isinstance(entry.get("items"), list) \
                else [entry]
            for a in items:
                if not isinstance(a, dict) or not (a.get("displayName")
                                                   or a.get("fullName")):
                    continue
                pos = a.get("position")
                out.append({
                    "player_id": _int(a.get("id")),
                    "player": a.get("displayName") or a.get("fullName"),
                    "position": (pos.get("abbreviation")
                                 if isinstance(pos, dict) else pos),
                    "status": ((a.get("status") or {}).get("type")
                               if isinstance(a.get("status"), dict)
                               else a.get("status")),
                })
        return out

    # ------------------------------------------------------------ game log
    def gamelog_rows(self, athlete_id) -> list[dict]:
        """One player's recent games, newest first: ``{event_id, min, pts,
        reb, ast, tpm}`` (values float or None when the log doesn't carry a
        column). Season rates, recent form, and variance are computed by the
        callers — this is just the honest rows.

        ESPN's ``common/v3`` gamelog nests the stat rows under
        ``seasonTypes[].categories[].events[]`` (the top-level ``categories``
        is usually a display scaffold, not the rows), with a separate
        ``events`` map of per-game metadata used to date them. We read both the
        nested and any flat shape, dedupe by event id, and sort newest-first
        off the metadata date so the recency-weighted callers see real order."""
        if self._src is None or not athlete_id:
            return []
        try:
            payload = self._src.get_athlete_gamelog(
                athlete_id, sport=self.league.espn_sport,
                league=self.league.espn_league)
        except Exception as exc:  # noqa: BLE001
            log.info("basketball: gamelog %s failed: %s", athlete_id, exc)
            return []
        top_idx = _stat_index(payload.get("labels"), payload.get("names"))
        # Per-game metadata map: {eventId: {gameDate, ...}} — dates the rows.
        meta = payload.get("events")
        meta = meta if isinstance(meta, dict) else {}
        out: list[dict] = []
        seen: set = set()
        for stat_idx, ev in self._gamelog_events(payload, top_idx):
            eid = ev.get("eventId") or ev.get("id")
            if eid is not None and eid in seen:
                continue
            if eid is not None:
                seen.add(eid)
            stats = ev.get("stats") or []
            info = ((meta.get(str(eid)) or meta.get(eid) or {})
                    if eid is not None else {})
            row = {"event_id": eid, "_date": info.get("gameDate"),
                   # Venue from the log metadata ('@' = road) — feeds the
                   # home/away split factor; None when the shape drifts.
                   "home": _home_flag(info.get("atVs"))}
            for stat, i in stat_idx.items():
                row[stat] = _stat_value(stats, i)
            out.append(row)
        # Newest-first: dated rows descending, undated keep ESPN's given order
        # after them (ESPN already lists recent first within a season type).
        dated = [r for r in out if r.get("_date")]
        undated = [r for r in out if not r.get("_date")]
        dated.sort(key=lambda r: r["_date"], reverse=True)
        return [{k: v for k, v in r.items() if k != "_date"}
                for r in (dated + undated)]

    @staticmethod
    def _gamelog_events(payload: dict, top_idx: dict):
        """Yield ``(stat_index, event)`` across every gamelog shape ESPN uses:
        the nested ``seasonTypes[].categories[].events[]`` (labels may live on
        the season type) and the flat top-level ``categories[].events[]``.
        Skips category blocks that carry no readable stat columns."""
        emitted = False
        for st in payload.get("seasonTypes") or []:
            st_idx = _stat_index(st.get("labels"), st.get("names")) or top_idx
            for cat in st.get("categories") or []:
                cat_idx = _stat_index(cat.get("labels"),
                                      cat.get("names")) or st_idx
                for ev in cat.get("events") or []:
                    if ev.get("stats"):
                        emitted = True
                        yield cat_idx, ev
        # Flat fallback only when the nested walk found nothing (older/other
        # ESPN shapes put the rows directly under top-level categories).
        if not emitted and top_idx:
            for cat in payload.get("categories") or []:
                cat_idx = _stat_index(cat.get("labels"),
                                      cat.get("names")) or top_idx
                for ev in cat.get("events") or []:
                    yield cat_idx, ev

    # ------------------------------------------------------------ injuries
    def team_injuries(self, team_id) -> list[dict]:
        """One team's current injury records (player/status/description) —
        the source's normalized shape, scoped to this league."""
        if self._src is None or not team_id:
            return []
        try:
            return self._src.get({"kind": "injuries", "team_id": team_id,
                                  "sport": self.league.espn_sport,
                                  "league": self.league.espn_league})
        except Exception as exc:  # noqa: BLE001
            log.info("basketball: injuries %s failed: %s", team_id, exc)
            return []

    # ------------------------------------------------------------ internals
    def _summary(self, game_id) -> dict:
        if self._src is None or not game_id:
            return {}
        try:
            return self._src.get_game_summary(
                game_id, sport=self.league.espn_sport,
                league=self.league.espn_league)
        except Exception as exc:  # noqa: BLE001
            log.info("basketball: summary %s failed: %s", game_id, exc)
            return {}


# ---------------------------------------------------------------- parsing
def _home_flag(at_vs) -> bool | None:
    """True (home) / False (road) from the gamelog metadata's ``atVs``
    marker ('vs' = home, '@' = road); None when absent/unrecognized."""
    s = str(at_vs or "").strip().lower()
    if s in ("vs", "vs.", "v"):
        return True
    if s in ("@", "at"):
        return False
    return None


def _stat_index(labels, names) -> dict:
    """``{our_stat: column_index}`` from a stat block's column vocabulary,
    preferring the display labels and falling back to the camelCase names.
    Empty when neither vocabulary matches anything — the caller then abstains
    for the whole block rather than misreading columns."""
    idx: dict = {}
    for i, lab in enumerate(labels or []):
        stat = _LABEL_TO_STAT.get(str(lab).strip().upper())
        if stat is not None and stat not in idx:
            idx[stat] = i
    for i, name in enumerate(names or []):
        stat = _NAME_TO_STAT.get(str(name).strip())
        if stat is not None and stat not in idx:
            idx[stat] = i
    return idx


def _stat_value(stats: list, i: int):
    """One stat cell as a float: plain numbers pass through; a made-attempted
    pair ('2-5') reads as the MADE count; minutes like '31' or '31:42' read as
    whole minutes. None for missing/unparseable (models abstain)."""
    if i is None or i >= len(stats):
        return None
    raw = stats[i]
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s in ("--", "-"):
        return None
    if ":" in s:                              # '31:42' → 31.7 minutes
        head, _, tail = s.partition(":")
        try:
            return round(float(head) + float(tail) / 60.0, 2)
        except (TypeError, ValueError):
            return None
    if "-" in s[1:]:                          # '2-5' → 2 made (not negative)
        try:
            return float(s.split("-")[0])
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
