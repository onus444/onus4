"""MLB outcome labels and canonical subject identity for memory.

Single responsibility: translate Kalshi ticker metadata (short codes like COL,
CHC) into the human-readable YES/NO clauses and the canonical team names the
memory layer keys on. Reporting and the dashboard import this module directly
so they never need an MLBNiche instance; the niche class delegates here too.
"""

from __future__ import annotations

import math

from engine.outcome_labels import OutcomeLabels, default_outcome_labels
from niches.mlb.known_teams import known_team

# market_type (as the ticker parser emits) → human-facing bet-type label. The
# SINGLE source of truth for how a bet's TYPE is named everywhere it surfaces:
# the dashboard's sortable "Bet Type" badge, Discord cards, and discovery
# metadata. Adding a Phase-2 player-prop type is one entry here, not a change in
# three places. ``unknown`` covers anything the parser couldn't classify.
_BET_TYPE_LABELS = {
    # Legacy game/team markets (no longer discovered or modeled — the niche is
    # player-props only) kept here only so historical settled rows still label.
    "match_winner": "Game Winner",
    "playoff": "Playoff Winner",
    "series_winner": "Series Winner",
    "total_runs": "Total Runs O/U",
    "world_series": "World Series",
    "unknown": "Other",
    # Player props — the single source of truth for the dashboard badge, the
    # bet-type filter, and Discord. New prop types land as one entry here.
    "player_home_run": "Player Home Run",
    "player_hits": "Player Hits",
    "player_strikeouts": "Pitcher Strikeouts",
    "player_pitcher_outs": "Pitcher Outs",
    "player_total_bases": "Player Total Bases",
    "player_stolen_bases": "Player Stolen Bases",
    "player_hits_runs_rbis": "Player Hits+Runs+RBIs",
    "player_walks": "Player Walks",
}

# market_type values that name a single PLAYER (not a team). Centralized so the
# label/outcome/subject helpers and discovery enrichment all agree on what a
# "player prop" is, and adding a prop type doesn't fan out edits.
PLAYER_PROP_TYPES = ("player_home_run", "player_hits", "player_strikeouts",
                     "player_pitcher_outs", "player_total_bases",
                     "player_stolen_bases", "player_hits_runs_rbis",
                     "player_walks")

# Of the player props, which name the PITCHER (opponent is a lineup) vs a batter
# (opponent is a starting pitcher). The matchup layer keys opposing-side lookups
# off this distinction.
PITCHER_PROP_TYPES = ("player_strikeouts", "player_pitcher_outs")

# market_type (our vocabulary) → The Odds API market key. The single crosswalk
# between how the engine names a bet type and how the tracked books name it —
# read by the prop-consensus fetch (which markets to request) and by the publish
# gate's "is this prop actually offered" check. A type with no entry here cannot
# be named on a tracked book, so it is unpublishable by definition.
ODDS_API_MARKET_KEYS = {
    "player_home_run": "batter_home_runs",
    "player_hits": "batter_hits",
    "player_total_bases": "batter_total_bases",
    "player_stolen_bases": "batter_stolen_bases",
    "player_hits_runs_rbis": "batter_hits_runs_rbis",
    "player_walks": "batter_walks",
    "player_strikeouts": "pitcher_strikeouts",
    "player_pitcher_outs": "pitcher_outs",
}


def bet_type_label(market_type: str | None) -> str:
    """Human-readable name for a market_type (e.g. 'Game Winner'). Falls back to
    a title-cased version of an unrecognized type, never an empty string, so the
    dashboard/Discord always have something concrete to display and sort on."""
    if not market_type:
        return _BET_TYPE_LABELS["unknown"]
    key = str(market_type).lower()
    if key in _BET_TYPE_LABELS:
        return _BET_TYPE_LABELS[key]
    return key.replace("_", " ").title()


def outcome_labels_from_metadata(meta: dict) -> OutcomeLabels:
    """Name the YES/NO sides of an MLB market for human-facing surfaces.

    YES is always the ticker's subject team (e.g. ``-COL`` → Colorado).
    Game/series/playoff winners read "Colorado Rockies win[s the series]";
    total-runs markets are over/under on the threshold, not a team."""
    mtype = meta.get("market_type")
    if mtype == "total_runs":
        thr = meta.get("threshold")
        thr_str = f"{thr}" if thr is not None else "the line"
        return OutcomeLabels(subject="Over",
                             yes=f"over {thr_str} total runs",
                             no=f"under {thr_str} total runs")
    if mtype in PLAYER_PROP_TYPES:
        return _player_prop_labels(meta, mtype)
    subj = meta.get("subject_team") or meta.get("team_a")
    if not subj:
        return default_outcome_labels(None)
    resolved = known_team(str(subj))
    name = resolved[1] if resolved else str(subj)
    verb = "wins the series" if mtype == "series_winner" else "wins"
    return OutcomeLabels(subject=str(subj),
                         yes=f"{name} {verb}",
                         no=f"{name} does not win")


# The stat noun each player prop counts, for human-facing YES/NO clauses.
_PROP_STAT_NOUN = {
    "player_strikeouts": "strikeouts",
    "player_pitcher_outs": "outs",
    "player_hits": "hits",
    "player_home_run": "home runs",
    "player_total_bases": "total bases",
    "player_stolen_bases": "stolen bases",
    "player_hits_runs_rbis": "hits+runs+RBIs",
    "player_walks": "walks",
}


def prop_line_clear(threshold, threshold_mode) -> int | None:
    """The smallest WHOLE count that satisfies an at-least line — the number the
    book really means. THE single rule: 'at least 1.5' clears at 2, not the
    truncated 1. None when there's no threshold. Over/under lines have no integer
    clear point (they're quoted as the half-line itself)."""
    if threshold is None:
        return None
    return math.ceil(float(threshold))


def prop_line_label(threshold, threshold_mode, stat: str = "") -> str:
    """A prop line rendered exactly as it should be read everywhere — '2+ total
    bases', 'over 5.5 strikeouts' — with the at-least ceiling applied so the
    displayed line always matches the line the model evaluated. The single source
    of truth for line text on cards, the board, and the report card.

    NOTE: this is the MARKET line, side-agnostic — it names the over/at-least
    event, not our lean. Any surface stating what WE called must go through
    ``prop_call_label`` (side-aware) instead, or a fade reads as an over."""
    stat = (stat or "").strip()
    if threshold is None:
        return stat or "the line"
    if (threshold_mode or "over") == "at_least":
        return f"{prop_line_clear(threshold, threshold_mode)}+ {stat}".strip()
    return f"over {float(threshold):g} {stat}".strip()


def prop_call_label(side, threshold, threshold_mode, stat: str = "") -> str:
    """OUR call on a prop line, side-aware — the text any public surface must use
    when stating what the system picked. A YES (back) lean reads as the line
    itself ('over 5.5 strikeouts', '2+ total bases'); a NO (fade/under) lean
    reads as the under ('under 5.5 strikeouts', 'under 2 total bases'). This is
    the formatter that keeps a fade from ever being presented as an over."""
    if str(side or "").upper() not in ("NO", "UNDER"):
        return prop_line_label(threshold, threshold_mode, stat)
    stat = (stat or "").strip()
    if threshold is None:
        return f"under {stat}".strip() if stat else "the under"
    if (threshold_mode or "over") == "at_least":
        clear = prop_line_clear(threshold, threshold_mode)
        return f"under {clear} {stat}".strip()
    return f"under {float(threshold):g} {stat}".strip()


def prop_stat_noun(market_type) -> str:
    """The stat noun a prop counts ('strikeouts', 'total bases'), or '' for an
    unknown type — the public accessor for call/receipt text."""
    return _PROP_STAT_NOUN.get(str(market_type or ""), "")


def _player_prop_labels(meta: dict, mtype: str) -> OutcomeLabels:
    """YES/NO clauses for a player count prop, honoring the Kalshi ``N+``
    (at-least) convention as well as a legacy over/under half-line."""
    player = (meta.get("subject_player_name") or meta.get("subject_player")
              or "the player")
    noun = _PROP_STAT_NOUN.get(mtype, "")
    thr = meta.get("threshold")
    at_least = meta.get("threshold_mode") == "at_least" \
        or mtype == "player_home_run"
    if at_least:
        # Home-run markets default to 1+ when no explicit line is parsed. Round
        # the line UP to the whole count it clears at, so a 1.5 line reads as the
        # 2+ it really is — never a truncated 1+.
        n = thr if thr is not None else (1 if mtype == "player_home_run"
                                         else None)
        clear = prop_line_clear(n, "at_least")
        n_str = f"{clear}" if clear is not None else "the line"
        return OutcomeLabels(
            subject=str(player),
            yes=f"{player} records {n_str}+ {noun}",
            no=f"{player} records fewer than {n_str} {noun}")
    thr_str = f"{thr}" if thr is not None else "the line"
    return OutcomeLabels(subject=str(player),
                         yes=f"{player} over {thr_str} {noun}",
                         no=f"{player} under {thr_str} {noun}")


def canonical_subjects(meta: dict) -> list[str]:
    """All subject identity strings this market should be remembered under.

    Returns both Kalshi short codes (COL, CHC) and canonical names
    (Colorado Rockies, Chicago Cubs) so ratings, calibration, and batch
    learnings cross-reference the same team instead of splitting records."""
    mtype = meta.get("market_type") or meta.get("match_type")
    if mtype == "total_runs":
        return []
    if mtype in PLAYER_PROP_TYPES:
        # A prop is remembered under the PLAYER, not the teams: keep the
        # canonical display name and the raw code so calibration/ratings for a
        # hitter never split across name spellings.
        out: list[str] = []
        for key in ("subject_player_name", "subject_player"):
            val = meta.get(key)
            if val and str(val) not in out:
                out.append(str(val))
        return out
    out: list[str] = []
    for code in (meta.get("subject_team") or meta.get("team_a"),
                 meta.get("opponent_team") or meta.get("team_b")):
        if not code:
            continue
        code = str(code)
        if code not in out:
            out.append(code)
        resolved = known_team(code)
        if resolved and resolved[1] not in out:
            out.append(resolved[1])
    return out


def learning_subject_key(meta: dict) -> str | None:
    """Canonical subject string for batch learnings (team_strength buckets).

    Keys on the full team name so learnings align with the online per-team
    ratings store; falls back to the raw short code when the crosswalk misses."""
    code = meta.get("team_a") or meta.get("subject_team")
    if not code:
        return None
    resolved = known_team(str(code))
    return resolved[1] if resolved else str(code)
