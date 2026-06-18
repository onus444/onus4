"""MLB outcome labels and canonical subject identity for memory.

Single responsibility: translate Kalshi ticker metadata (short codes like COL,
CHC) into the human-readable YES/NO clauses and the canonical team names the
memory layer keys on. Reporting and the dashboard import this module directly
so they never need an MLBNiche instance; the niche class delegates here too.
"""

from __future__ import annotations

from engine.outcome_labels import OutcomeLabels, default_outcome_labels
from niches.mlb.known_teams import known_team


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
    subj = meta.get("subject_team") or meta.get("team_a")
    if not subj:
        return default_outcome_labels(None)
    resolved = known_team(str(subj))
    name = resolved[1] if resolved else str(subj)
    verb = "wins the series" if mtype == "series_winner" else "wins"
    return OutcomeLabels(subject=str(subj),
                         yes=f"{name} {verb}",
                         no=f"{name} does not win")


def canonical_subjects(meta: dict) -> list[str]:
    """All subject identity strings this market should be remembered under.

    Returns both Kalshi short codes (COL, CHC) and canonical names
    (Colorado Rockies, Chicago Cubs) so ratings, calibration, and batch
    learnings cross-reference the same team instead of splitting records."""
    if (meta.get("market_type") or meta.get("match_type")) == "total_runs":
        return []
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
