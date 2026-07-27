"""How much of the board the model actually knows something about.

Single responsibility: count, per stat, how many of today's players have a
rate built from their OWN minutes versus how many would only get their
position's league average. Pure — players in, a report out.

This exists because the abstain rule in ``prop_specs`` is invisible by
design: a prop that declines to publish leaves no trace on the board, and a
board that quietly halves looks identical to a quiet matchday. CLAUDE.md
RULE 1 corollary 3 — every degradation must be countable — so the enforcement
and the measurement ship together.

Read it as a coverage percentage per prop. ``shots`` sitting at 0% is not a
bug report about this module; it is the honest statement that FPL publishes
no shot counts and the per-match history hasn't accumulated yet.
"""

from __future__ import annotations

from niches.soccer.priors import BASELINE_ONLY, rate_source

# The counting stats a rate is required for. Saves is deliberately absent:
# it isn't priced from a per-90 rate at all (it's opponent volume × stopped
# share), so its own coverage question is a different one.
RATE_STATS = ("shots", "shots_on_target", "goal", "assists")


def coverage(players, stats=RATE_STATS) -> dict:
    """``{stat: {real, baseline_only, rate, sources}}`` over the players given.

    ``real`` counts players whose rate comes from their own minutes (this
    season or last); ``baseline_only`` counts those who would be priced as a
    generic occupant of their position. ``rate`` is the share we actually know
    something about — None when there were no players to judge."""
    out: dict = {}
    rows = [p for p in players or [] if isinstance(p, dict)]
    for stat in stats:
        counts = {"current": 0, "prior": 0, BASELINE_ONLY: 0}
        for p in rows:
            counts[_source(p, stat)] += 1
        real = counts["current"] + counts["prior"]
        total = real + counts[BASELINE_ONLY]
        out[stat] = {
            "real": real,
            "baseline_only": counts[BASELINE_ONLY],
            "rate": round(real / total, 4) if total else None,
            "sources": dict(counts),
        }
    return out


def summarize(reports) -> dict:
    """Fold several matches' coverage reports into one for the slate."""
    total: dict = {}
    for rep in reports or []:
        for stat, entry in (rep or {}).items():
            agg = total.setdefault(stat, {"real": 0, "baseline_only": 0})
            agg["real"] += int(entry.get("real") or 0)
            agg["baseline_only"] += int(entry.get("baseline_only") or 0)
    for entry in total.values():
        n = entry["real"] + entry["baseline_only"]
        entry["rate"] = round(entry["real"] / n, 4) if n else None
    return total


def blind_stats(report: dict | None, threshold: float = 0.0) -> list:
    """Stats whose coverage is at or below ``threshold`` — the ones the model
    is currently blind on, named so they can be reported rather than merely
    suffered. Default 0.0 means "we know nothing at all about this stat"."""
    out = []
    for stat, entry in sorted((report or {}).items()):
        rate = entry.get("rate")
        if rate is not None and rate <= threshold:
            out.append(stat)
    return out


def _source(player: dict, stat: str) -> str:
    return rate_source(
        current_total=(player.get("current_totals") or {}).get(stat),
        current_minutes=player.get("current_minutes"),
        prior_total=(player.get("prior_totals") or {}).get(stat),
        prior_minutes=player.get("prior_minutes"))
