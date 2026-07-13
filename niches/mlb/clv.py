"""Closing-line grading — did our published call beat the market's final word?

Single responsibility: for a day's SETTLED published angles, read the closing
player-prop consensus (the Odds API historical snapshot at first pitch) and
stamp each ledger row with ``closing_market_prob`` (the event's probability at
close) and ``clv`` — our side's closing probability minus its probability when
we published. Positive CLV = the market moved TOWARD our call after we made it:
the sharpest 'was this actually a good bet' signal, independent of any one
game's outcome. The box-score receipt says whether the call HIT; CLV says
whether it was SHARP.

Credit discipline: historical odds cost 10 per market per region per event, so
this pass (a) requests only the market types actually published for each game,
(b) enforces a hard DAILY credit cap on top of the shared monthly budget, and
(c) is idempotent — graded rows drop out of the join, so a capped day resumes
where it left off if re-run. Owns no SQL (repos) and no fetching (the
normalizer); it maps identities, budgets, and does the one subtraction.
"""

from __future__ import annotations

import logging

from niches.mlb.labels import ODDS_API_MARKET_KEYS
from niches.mlb.player_names import normalize_player_name

log = logging.getLogger(__name__)

# A closing record whose line differs from ours by more than this is a
# different bet — never graded against it.
_LINE_TOLERANCE = 0.5


def grade_closing_lines(memory, normalizer, date_ct: str, *,
                        daily_credit_cap: int = 250,
                        cost_fn=None, sport: str = "mlb",
                        market_keys: dict | None = None) -> int:
    """Grade every still-ungraded settled published angle for ``date_ct``
    against its game's closing consensus. Returns rows graded. Best-effort —
    any per-game failure skips that game, never raises.

    ``cost_fn(markets) -> credits`` estimates one historical snapshot's cost
    (defaults to the documented 10 x markets x 1 region) so the daily cap is
    enforced BEFORE spending."""
    feed = getattr(memory, "output_feed", None) if memory else None
    thesis = getattr(memory, f"{sport}_thesis", None) if memory else None
    keys = market_keys if market_keys is not None else ODDS_API_MARKET_KEYS
    if feed is None or thesis is None or normalizer is None:
        return 0
    pending = feed.angles_needing_clv(date_ct, sport=sport)
    if not pending:
        return 0
    cost_fn = cost_fn or (lambda markets: 10 * max(1, len(markets)))

    graded = 0
    spent = 0
    events_cache: dict[str, list] = {}
    by_game = _group_by_game(pending)
    for game_pk, angles in by_game.items():
        market_keys_game = sorted({keys.get(a.get("market_type"))
                                   for a in angles} - {None})
        if not market_keys_game:
            continue
        first_pitch = angles[0].get("first_pitch")
        cost = cost_fn(market_keys_game) \
            + (0 if first_pitch in events_cache else 1)
        if spent + cost > daily_credit_cap:
            log.info("mlb clv: daily credit cap reached (%d/%d) — %d game(s) "
                     "resume tomorrow", spent, daily_credit_cap,
                     len(by_game) - len([g for g in by_game if g == game_pk]))
            break
        event_id = _match_event(normalizer, events_cache, first_pitch,
                                angles[0].get("home_team"),
                                angles[0].get("away_team"))
        if not event_id:
            continue
        try:
            records = normalizer.get_player_props_at(event_id, first_pitch,
                                                     market_keys_game)
        except Exception as exc:  # noqa: BLE001 — one game ≠ stop the pass
            log.info("mlb clv: closing props failed for %s: %s", game_pk, exc)
            continue
        spent += cost
        graded += _grade_game(thesis, angles, records, keys)
    if graded:
        log.info("mlb clv: graded %d angle(s) vs the close (~%d credits)",
                 graded, spent)
    return graded


# ------------------------------------------------------------------ internals
def _group_by_game(pending: list[dict]) -> dict:
    by_game: dict = {}
    for a in pending:
        pk = a.get("game_pk")
        if pk is not None:
            by_game.setdefault(pk, []).append(a)
    return by_game


def _match_event(normalizer, cache: dict, first_pitch, home, away):
    """The Odds-API event id for a game, from the events snapshot at first
    pitch, matched by team names. None when unmatchable (grading skips)."""
    if not first_pitch or not home or not away:
        return None
    if first_pitch not in cache:
        try:
            cache[first_pitch] = normalizer.get_historical_events(first_pitch)
        except Exception:  # noqa: BLE001
            cache[first_pitch] = []
    want_home, want_away = _team_key(home), _team_key(away)
    for e in cache[first_pitch]:
        if _team_key(e.get("home_team")) == want_home \
                and _team_key(e.get("away_team")) == want_away:
            return e.get("event_id")
    return None


def _grade_game(thesis_repo, angles: list[dict], records: list[dict],
                keys: dict | None = None) -> int:
    """Stamp each angle in one game against its matching closing record."""
    index: dict[tuple, dict] = {}
    for r in records or []:
        nk = normalize_player_name(r.get("player") or "")
        if nk and r.get("prob") is not None:
            index[(r.get("market_key"), nk)] = r
    graded = 0
    keys = keys if keys is not None else ODDS_API_MARKET_KEYS
    for a in angles:
        key = (keys.get(a.get("market_type")),
               normalize_player_name(a.get("player") or ""))
        rec = index.get(key)
        if rec is None:
            continue
        if not _same_line(a.get("line"), rec.get("point")):
            continue
        closing_event = float(rec["prob"])
        clv = _clv(a.get("side"), a.get("market_prob"), closing_event)
        try:
            thesis_repo.record_clv(a["thesis_ledger_id"], round(closing_event, 4),
                                   clv)
            graded += 1
        except Exception:  # noqa: BLE001 — one row ≠ stop the game
            log.exception("mlb clv: persist failed for ledger id %s",
                          a.get("thesis_ledger_id"))
    return graded


def _clv(side, publish_event_prob, closing_event_prob) -> float | None:
    """Our SIDE's closing prob minus its publish-time prob. None without a
    publish price (nothing to compare — the closing prob still persists)."""
    if publish_event_prob is None:
        return None
    is_yes = str(side or "").upper() == "YES"
    pub = float(publish_event_prob) if is_yes else 1.0 - float(publish_event_prob)
    close = float(closing_event_prob) if is_yes else 1.0 - float(closing_event_prob)
    return round(close - pub, 4)


def _same_line(ours, theirs) -> bool:
    """A missing point on either side is tolerated (Yes/No props have none);
    when both exist they must be the same bet."""
    if ours is None or theirs is None:
        return True
    try:
        return abs(float(ours) - float(theirs)) <= _LINE_TOLERANCE
    except (TypeError, ValueError):
        return False


def _team_key(name) -> str:
    return " ".join(str(name or "").lower().split())
