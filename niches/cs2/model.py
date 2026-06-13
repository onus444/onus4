"""CS2 quant model: recency-weighted Elo fit + form, with shrinkage.

Ratings are re-fit from the match-history source on every scan (the dataset
is small — hundreds of matches — so a full refit is cheap and avoids state
files that drift). Tier weighting trusts big-LAN results more than online
qualifiers; recency weighting decays old matches with a configurable
half-life.

CS2 is structurally noisier than chess (roster swaps, map vetoes, online
vs LAN), so the model deliberately shrinks toward 0.5 and caps its own
confidence — overconfident probabilities are how a noisy niche bleeds money
through the edge engine.
"""

from __future__ import annotations

import math
import time

from config import cfg_get
from niches.cs2.features import TeamFeatures, team_form

MODEL_NAME = "cs2_elo_form_v1"
MAP_WINNER_MODEL_NAME = "cs2_map_winner_baseline_v1"


def fit_elo(matches: list[dict], es_cfg, now: float | None = None) -> dict[str, float]:
    """Single chronological Elo pass with tier + recency weighting."""
    now = now or time.time()
    initial = cfg_get(es_cfg, "elo_initial", 1500.0)
    k_base = cfg_get(es_cfg, "elo_k", 32.0)
    tier_w = cfg_get(es_cfg, "elo_tier_weights", {1: 1.2, 2: 1.0, 3: 0.8})
    half_life = cfg_get(es_cfg, "elo_half_life_days", 60.0) * 86400.0

    ratings: dict[str, float] = {}
    for m in sorted(matches, key=lambda m: m.get("played_at", 0)):
        a, b, w = m.get("team_a"), m.get("team_b"), m.get("winner")
        if not a or not b or w not in (a, b):
            continue
        ra = ratings.get(a, initial)
        rb = ratings.get(b, initial)
        ea = 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))
        age = max(0.0, now - m.get("played_at", now))
        recency = 0.5 ** (age / half_life) if half_life > 0 else 1.0
        k = k_base * tier_w.get(m.get("event_tier", 2), 1.0) * recency
        sa = 1.0 if w == a else 0.0
        ratings[a] = ra + k * (sa - ea)
        ratings[b] = rb - k * (sa - ea)
    return ratings


def win_probability(team_a: str, team_b: str, matches: list[dict],
                    es_cfg) -> tuple[float, float, str, dict] | None:
    """Returns (prob_a, confidence, rationale, features) or None if data is
    too thin to honestly price the matchup."""
    min_matches = cfg_get(es_cfg, "min_matches_per_team", 4)
    form_n = cfg_get(es_cfg, "form_matches", 5)

    fa = team_form(team_a, matches, form_n)
    fb = team_form(team_b, matches, form_n)
    if fa is None or fb is None:
        return None
    if fa.matches_played < min_matches or fb.matches_played < min_matches:
        return None

    ratings = fit_elo(matches, es_cfg)
    fa.elo = ratings.get(team_a, cfg_get(es_cfg, "elo_initial", 1500.0))
    fb.elo = ratings.get(team_b, cfg_get(es_cfg, "elo_initial", 1500.0))

    form_pts = cfg_get(es_cfg, "form_elo_points", 50.0)
    eff_a = fa.elo + form_pts * (fa.recent_score - 0.5)
    eff_b = fb.elo + form_pts * (fb.recent_score - 0.5)
    raw = 1.0 / (1.0 + 10 ** (-(eff_a - eff_b) / 400.0))

    shrink = cfg_get(es_cfg, "shrink_toward_half", 0.15)
    prob = 0.5 + (raw - 0.5) * (1.0 - shrink)

    # Confidence scales with how much data backs each rating, hard-capped.
    max_conf = cfg_get(es_cfg, "max_confidence", 0.7)
    depth = min(fa.matches_played, fb.matches_played)
    confidence = min(max_conf, 0.3 + 0.04 * depth)

    rationale = (
        f"{team_a} elo {fa.elo:.0f} (form {fa.recent_score:.2f}, "
        f"n={fa.matches_played}) vs {team_b} elo {fb.elo:.0f} "
        f"(form {fb.recent_score:.2f}, n={fb.matches_played}): raw {raw:.3f}, "
        f"shrunk → {prob:.3f}"
    )
    features = {
        "team_a": team_a, "elo_a": round(fa.elo, 1), "form_a": fa.recent_score,
        "matches_a": fa.matches_played,
        "team_b": team_b, "elo_b": round(fb.elo, 1), "form_b": fb.recent_score,
        "matches_b": fb.matches_played,
        "shrink": shrink,
    }
    return prob, confidence, rationale, features


def backtest(matches: list[dict], es_cfg, limit: int = 200) -> dict:
    """Walk-forward backtest: for each match (chronological), predict with
    only PRIOR matches, then score. No look-ahead — the fit excludes the
    match being predicted."""
    eps = 1e-9
    ordered = sorted(matches, key=lambda m: m.get("played_at", 0))[:limit]
    brier = logloss = 0.0
    n = 0
    warmup = cfg_get(es_cfg, "min_matches_per_team", 4)
    for i, m in enumerate(ordered):
        a, b, w = m.get("team_a"), m.get("team_b"), m.get("winner")
        if not a or not b or w not in (a, b):
            continue
        history = ordered[:i]
        seen_a = sum(1 for h in history if a in (h.get("team_a"), h.get("team_b")))
        seen_b = sum(1 for h in history if b in (h.get("team_a"), h.get("team_b")))
        if seen_a < warmup or seen_b < warmup:
            continue
        ratings = fit_elo(history, es_cfg, now=m.get("played_at"))
        ra = ratings.get(a, cfg_get(es_cfg, "elo_initial", 1500.0))
        rb = ratings.get(b, cfg_get(es_cfg, "elo_initial", 1500.0))
        raw = 1.0 / (1.0 + 10 ** (-(ra - rb) / 400.0))
        shrink = cfg_get(es_cfg, "shrink_toward_half", 0.15)
        p = 0.5 + (raw - 0.5) * (1.0 - shrink)
        result = 1.0 if w == a else 0.0
        brier += (p - result) ** 2
        logloss += -(result * math.log(p + eps) + (1 - result) * math.log(1 - p + eps))
        n += 1
    if n == 0:
        return {"model": MODEL_NAME, "n": 0}
    return {
        "model": MODEL_NAME,
        "n": n,
        "brier": round(brier / n, 4),
        "log_loss": round(logloss / n, 4),
        "note": "walk-forward over match-history source (sample data unless "
                "ONUS4_CS2_API_URL is set)",
    }
