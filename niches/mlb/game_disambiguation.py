"""Pick exactly one game for a prop on a doubleheader day — or abstain.

Single responsibility: given the candidate games a team/pitcher is in today and
the prop's discovery metadata, return EXACTLY one game or ``None``. On a
doubleheader both games share the same two teams, so opponent/venue can't tell
them apart — the discriminators that matter are the ticker's game date+time and
the schedule's ``game_num``. When no signal separates two same-teams games we
ABSTAIN (return None) rather than guess and price the wrong game.

It speaks games and metadata only — no schedule fetching (the slate's job), no
probabilities (the models'), no ticker parsing (the parser's). Never raises.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

log = logging.getLogger(__name__)


def disambiguate_game(candidates: list[dict], meta: dict):
    """``(game, flags)`` — exactly one game (flags ``[]``) or ``(None, flags)``.

    ``flags`` is ``["ambiguous_game"]`` when two-plus same-teams games remain and
    no ticker date/time or game number separates them, so the caller abstains
    instead of guessing."""
    games = [g for g in (candidates or []) if g]
    if not games:
        return None, []
    if len(games) == 1:
        return games[0], []

    # 1. Ticker game date narrows to the right calendar day first.
    gd = _meta_date(meta)
    if gd:
        dated = [g for g in games if _game_date(g) == gd]
        if dated:
            games = dated
            if len(games) == 1:
                return games[0], []

    # 2. Opponent (id, then name) — separates cross-matchup ambiguity, not a DH.
    games = _filter_by_opponent(games, meta) or games
    if len(games) == 1:
        return games[0], []

    # 3. Explicit game number from discovery metadata (1 or 2).
    gnum = _meta_game_number(meta)
    if gnum is not None:
        numbered = [g for g in games if _game_num(g) == gnum]
        if len(numbered) == 1:
            return numbered[0], []

    # 4. Closest scheduled start to the ticker's stated start time. This is the
    #    reliable DH discriminator: Game 2 of a split DH starts hours after
    #    Game 1, and the ticker carries the UTC start.
    target = _ticker_epoch(meta)
    if target is not None:
        best = _closest_by_time(games, target)
        if best is not None:
            return best, []

    # Two-plus same-teams games and nothing tells them apart — never guess.
    log.info("mlb disambiguation: %d candidate games, none separable "
             "(date=%s gnum=%s) — abstaining", len(games), gd, gnum)
    return None, ["ambiguous_game"]


# --------------------------------------------------------------- meta readers
def _meta_date(meta: dict) -> str | None:
    raw = meta.get("game_date") or meta.get("resolved_game_datetime") \
        or meta.get("game_datetime")
    if not raw:
        return None
    return str(raw)[:10]  # 'YYYY-MM-DD' prefix of either a date or an ISO dt


def _meta_game_number(meta: dict):
    for key in ("game_number", "game_num", "doubleheader_game"):
        v = meta.get(key)
        if v is None:
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            continue
    return None


def _opponent_ids(meta: dict) -> set:
    out = set()
    for key in ("opponent_team_id", "opponent_team_id_resolved"):
        v = meta.get(key)
        if v is not None:
            try:
                out.add(int(v))
            except (TypeError, ValueError):
                pass
    return out


def _opponent_names(meta: dict) -> set:
    out = set()
    for key in ("opponent_team_name", "opponent_team"):
        v = meta.get(key)
        if v:
            out.add(str(v).lower())
    return out


def _filter_by_opponent(games: list[dict], meta: dict) -> list[dict]:
    ids = _opponent_ids(meta)
    names = _opponent_names(meta)
    if not ids and not names:
        return []
    matched = []
    for g in games:
        side_ids = {g.get("home_id"), g.get("away_id")}
        side_names = {str(g.get("home_team") or "").lower(),
                      str(g.get("away_team") or "").lower()}
        if (ids and ids & {i for i in side_ids if i is not None}) \
                or (names and names & {n for n in side_names if n}):
            matched.append(g)
    return matched


# --------------------------------------------------------------- game readers
def _game_date(game: dict) -> str | None:
    raw = game.get("game_date") or game.get("game_datetime")
    return str(raw)[:10] if raw else None


def _game_num(game: dict):
    v = game.get("game_num")
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _ticker_epoch(meta: dict) -> float | None:
    """UTC epoch from the ticker's ``game_date`` + ``game_time_utc`` ('HHMM'),
    or None when either is missing/unparsable."""
    date = _meta_date(meta)
    hhmm = meta.get("game_time_utc")
    if not date or not hhmm:
        return None
    text = str(hhmm).strip()
    if len(text) != 4 or not text.isdigit():
        return None
    try:
        dt = datetime(int(date[0:4]), int(date[5:7]), int(date[8:10]),
                      int(text[0:2]), int(text[2:4]), tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    return dt.timestamp()


def _game_epoch(game: dict) -> float | None:
    raw = game.get("game_datetime")
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _closest_by_time(games: list[dict], target: float) -> dict | None:
    """The game whose start is nearest ``target``, or None when no candidate has
    a parseable start time. A 6h+ nearest gap is treated as 'no real match' so a
    stray ticker time never forces a wrong pick."""
    best = None
    best_gap = None
    for g in games:
        epoch = _game_epoch(g)
        if epoch is None:
            continue
        gap = abs(epoch - target)
        if best_gap is None or gap < best_gap:
            best, best_gap = g, gap
    if best is None or best_gap is None or best_gap > 6 * 3600:
        return None
    return best
