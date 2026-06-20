"""Kalshi MLB ticker parsing.

Single responsibility: turn a Kalshi MLB ticker string into structured metadata
(market type, the two teams as kalshi short codes, which is home, the game date,
and the over/under threshold for totals). Pure string work — no network, no team
resolution (that's the resolver's job). Robust by design: an unrecognized or
slightly-changed ticker returns a ``market_type='unknown'`` dict with a
``parse_error`` note rather than raising, so one odd ticker never stops discovery.

Observed Kalshi MLB ticker conventions (verify against the live catalog as it
evolves):

    KXMLBGAME-{YYMMMDD}{HHMM}{AWAY}{HOME}-{SUBJECT}     daily game winner
    KXMLBSERIES-{YYMMMDD}{AWAY}{HOME}-{SUBJECT}         series winner (3-4 games)
    KXMLBTOTALRUNS-{YYMMMDD}{HHMM}{AWAY}{HOME}-{THRESH} over/under total runs
    KXMLBPLAYOFF-{YYMMMDD}{HHMM}{AWAY}{HOME}-{SUBJECT}  playoff game/series winner
    KXMLBWORLDSERIES-{SUBJECT}                          season-long large field

where ``{YYMMMDD}`` is e.g. ``26JUN15``, ``{HHMM}`` is the 4-digit UTC start time
(e.g. ``1410``; present on per-game tickers, absent on season-long series ones),
and ``{AWAY}{HOME}`` are concatenated 2-3 letter team short codes (e.g.
``CLEMIL`` → away CLE, home MIL).
"""

from __future__ import annotations

import logging
import re

from niches.mlb.known_teams import KNOWN_SHORTS, known_team

log = logging.getLogger(__name__)

_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

# Real Kalshi MLB game/totals tickers carry a 4-digit UTC start time between the
# date and the team codes (``26JUN18`` + ``1410`` + ``CLEMIL``). It's optional in
# the pattern so the older time-less convention (and series/playoff tickers, which
# omit it) still parse. Team codes allow digits defensively — some Kalshi sports
# series use numeric club identifiers; greedy time wins the 4-digit prefix.
_DATE_TEAMS_SUBJECT = re.compile(
    r"^(?P<date>\d{2}[A-Z]{3}\d{2})(?P<time>\d{4})?"
    r"(?P<teams>[A-Z0-9]+)-(?P<subject>[A-Z0-9.]+)$")
_DATE_TEAMS_THRESHOLD = re.compile(
    r"^(?P<date>\d{2}[A-Z]{3}\d{2})(?P<time>\d{4})?"
    r"(?P<teams>[A-Z0-9]+)-(?P<threshold>[\d.]+)$")

# series prefix → (market_type, parser)
_GAME_PREFIXES = {
    "KXMLBGAME": "match_winner",
    "KXMLBSERIES": "series_winner",
    "KXMLBPLAYOFF": "playoff",
}


def _parse_date(token: str) -> str | None:
    """``26JUN15`` → ``2026-06-15`` ISO date, or None when malformed."""
    m = re.match(r"^(\d{2})([A-Z]{3})(\d{2})$", token)
    if not m:
        return None
    yy, mon, dd = m.group(1), m.group(2), m.group(3)
    month = _MONTHS.get(mon)
    if month is None:
        return None
    try:
        return f"20{yy}-{month:02d}-{int(dd):02d}"
    except ValueError:
        return None


def _split_teams(teams: str) -> tuple[str, str] | None:
    """Split a concatenated ``{AWAY}{HOME}`` string into two known short codes.
    Tries every split point and accepts the first where BOTH halves are real
    short codes — handles the mix of 2- and 3-letter codes (KC, SD vs LAD)."""
    n = len(teams)
    for i in range(2, n - 1):
        a, b = teams[:i], teams[i:]
        if a in KNOWN_SHORTS and b in KNOWN_SHORTS:
            return a, b
    return None


def _unknown(ticker: str, reason: str) -> dict:
    log.debug("mlb ticker parse failed: %s (%s)", ticker, reason)
    return {"market_type": "unknown", "matched_by": "no_match",
            "parse_error": reason, "ticker": ticker}


# Player-prop event segment: ``26JUN201915CLEHOU`` = date + optional 4-digit UTC
# start + concatenated away/home short codes. The middle segment of a daily
# prop ticker (KXMLBHRR-26JUN201915CLEHOU-HOUYDIAZ21-5).
_PROP_EVENT = re.compile(
    r"^(?P<date>\d{2}[A-Z]{3}\d{2})(?P<time>\d{4})?(?P<teams>[A-Z]+)$")


def parse_prop_ticker_context(ticker: str) -> dict:
    """Game context for a single-game PLAYER-PROP ticker, parsed straight from
    the ticker string — ``{game_date, game_time_utc, away_team, home_team,
    subject_team, opponent_team, is_home}`` (short codes; team ids are resolved
    downstream by discovery._enrich). ``{}`` when the ticker isn't a dated
    single-game prop. Pure string work; never raises.

    This is what lets the prop pipeline pin the EXACT game (and the right side of
    a doubleheader) before lineups post: the ticker already names the date, the
    UTC start, both teams, and — via the market segment's leading short code —
    which side the prop's player is on."""
    parts = (ticker or "").split("-")
    if len(parts) < 2:
        return {}
    m = _PROP_EVENT.match(parts[1])
    if not m:
        return {}
    teams = _split_teams(m.group("teams"))
    if teams is None:
        return {}
    away, home = teams
    out: dict = {
        "away_team": away,
        "home_team": home,
        "game_date": _parse_date(m.group("date")),
        "game_time_utc": m.group("time"),
    }
    # The market segment (parts[2], e.g. 'HOUYDIAZ21') leads with the subject's
    # own team short code, so we know which side — and the opponent — without a
    # lineup or a stats lookup.
    if len(parts) >= 3:
        seg = parts[2]
        subject = home if seg.startswith(home) else (
            away if seg.startswith(away) else None)
        if subject:
            out["subject_team"] = subject
            out["opponent_team"] = away if subject == home else home
            out["is_home"] = subject == home
    return {k: v for k, v in out.items() if v is not None}


def parse_mlb_ticker(ticker: str) -> dict:
    """Parse a Kalshi MLB ticker into structured metadata. Always returns a dict
    (never raises); ``market_type='unknown'`` with a ``parse_error`` on failure.

    Returned keys (by type):
      match_winner / playoff / series_winner:
        market_type, subject_team, opponent_team, home_team, away_team,
        is_home, game_date, series, matched_by
      total_runs:
        market_type, home_team, away_team, threshold, game_date, series
      world_series:
        market_type, subject_team, series
    """
    if not ticker:
        return _unknown(ticker, "empty ticker")
    parts = ticker.split("-", 1)
    series = parts[0].upper()
    rest = parts[1] if len(parts) > 1 else ""

    if series == "KXMLBWORLDSERIES":
        subject = rest.split("-")[0] if rest else ""
        team = known_team(subject)
        return {
            "market_type": "world_series",
            "subject_team": subject,
            "subject_team_id": team[0] if team else None,
            "series": series,
            "matched_by": "ticker_world_series",
        }

    if series == "KXMLBTOTALRUNS":
        m = _DATE_TEAMS_THRESHOLD.match(rest)
        if not m:
            return _unknown(ticker, "totalruns body did not match")
        teams = _split_teams(m.group("teams"))
        if teams is None:
            return _unknown(ticker, f"could not split teams {m.group('teams')!r}")
        away, home = teams
        try:
            threshold = float(m.group("threshold"))
        except ValueError:
            return _unknown(ticker, "bad threshold")
        return {
            "market_type": "total_runs",
            "away_team": away,
            "home_team": home,
            "team_a": away,
            "team_b": home,
            "threshold": threshold,
            "game_date": _parse_date(m.group("date")),
            "game_time_utc": m.group("time"),
            "series": series,
            "matched_by": "ticker_totalruns",
        }

    market_type = _GAME_PREFIXES.get(series)
    if market_type is None:
        return _unknown(ticker, f"unknown series prefix {series!r}")

    m = _DATE_TEAMS_SUBJECT.match(rest)
    if not m:
        return _unknown(ticker, f"{series} body did not match")
    teams = _split_teams(m.group("teams"))
    if teams is None:
        return _unknown(ticker, f"could not split teams {m.group('teams')!r}")
    away, home = teams
    subject = m.group("subject")
    if subject not in KNOWN_SHORTS:
        return _unknown(ticker, f"subject {subject!r} not a known team")
    opponent = home if subject == away else away
    return {
        "market_type": market_type,
        "subject_team": subject,
        "opponent_team": opponent,
        "home_team": home,
        "away_team": away,
        "team_a": subject,
        "team_b": opponent,
        "is_home": subject == home,
        "game_date": _parse_date(m.group("date")),
        "game_time_utc": m.group("time"),
        "series": series,
        "matched_by": f"ticker_{market_type}",
    }
