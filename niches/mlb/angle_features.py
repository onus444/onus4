"""The complete training-feature snapshot of a delivered angle.

Single responsibility: from a fully-enriched prop meta and the model's prediction,
assemble the entire, JSON-safe vector of signals the system used to make the angle
— across every data source (Stats API rates/splits/lineup/umpire, Baseball Savant
expected stats + barrels + arsenal, park, weather, rolling form, regression,
injury, market consensus/staking). This is what gets persisted alongside the
settled outcome so eventual retraining sees the full picture, not just the
derived factors the models happened to stamp.

It owns no fetching and no math — it READS already-resolved fields. The allowlist
below IS the retraining schema: adding a signal to an angle means adding its key
here, in one place, so the training store and the live features never drift.
"""

from __future__ import annotations

# Every signal worth learning from, grouped by source/concept. Model prediction
# features (rates, expected values, derived factors) are merged in on top of these
# raw inputs, so a settled row carries BOTH the inputs and what the model made of
# them.
_TRAINING_KEYS: tuple[str, ...] = (
    # --- identity & context ---
    "subject_player_id", "subject_player_team_id", "opponent_team_id",
    "home_team_id", "away_team_id", "matched_game_pk", "game_datetime",
    # --- lineup (Stats API) ---
    "expected_pa", "lineup_slot_pa", "lineup_confirmed", "lineup_fingerprint",
    # --- platoon / handedness splits (Stats API) ---
    "platoon_factor", "batter_bats", "pitcher_throws", "batter_vs_hand_ops",
    "batter_overall_ops", "platoon_vs_hand_pa",
    # --- opposing-side matchup (Stats API + park/weather) ---
    "opp_pitcher_hr9", "opp_pitcher_k9", "opp_team_k_pct",
    "opposing_pitcher_name", "park_factor", "weather_hr_factor",
    "matchup_history",
    # --- Statcast batter (Baseball Savant) ---
    "statcast_hr_factor", "statcast_hits_factor", "statcast_tb_factor",
    "statcast_barrel_pct", "statcast_hard_hit_pct", "statcast_xwoba",
    "statcast_xba", "statcast_xslg", "statcast_iso",
    # --- Statcast pitcher / strikeouts (Savant arsenal + expected) ---
    "statcast_k_factor", "statcast_csw_pct", "statcast_whiff_pct",
    # --- rolling recent form (Stats API game logs) ---
    "rolling_hr_rate", "rolling_hit_rate", "rolling_tb_rate", "rolling_k9",
    "rolling_games_sample", "rolling_starts_sample",
    # --- workload (pitcher) & umpire & pitch mix ---
    "expected_ip", "workload_starts", "home_plate_umpire", "umpire_k_factor",
    "umpire_hits_factor", "pitch_mix_hr_factor", "pitch_mix_hits_factor",
    # --- xStats regression (the value signal) ---
    "regression_delta", "regression_strength", "regression_due",
    # --- injury / availability (ESPN) ---
    "injury_status",
    # --- market consensus + staking (Odds API) ---
    "market_prob", "market_line", "edge_vs_market", "ev_pct",
    "kelly_fraction", "stake_units", "bet_recommended",
    # --- data-completeness stamp ---
    "enrichment_present", "validation_flags", "validation_ok",
)


def build_training_features(meta: dict, pred) -> dict:
    """The full JSON-safe feature snapshot for one angle: the model's own feature
    stamp plus every raw enrichment signal present in ``meta``. Missing signals are
    simply absent (never fabricated), so the record honestly reflects what data was
    available when the angle was made."""
    out: dict = {}
    for key in _TRAINING_KEYS:
        val = (meta or {}).get(key)
        if val is not None:
            out[key] = _safe(val)
    # The model's curated stamp (rates, expected value, prop_target) on top — its
    # keys win, since they're the priced-from values.
    for key, val in (getattr(pred, "features", None) or {}).items():
        if val is not None:
            out[key] = _safe(val)
    return out


def merge_staking(features: dict, staking: dict) -> None:
    """Fold a post-pricing staking assessment into an angle's feature snapshot in
    place (staking is computed after the angle is built)."""
    for key in ("market_prob", "market_line", "edge_vs_market", "ev_pct",
                "kelly_fraction", "stake_units", "bet_recommended"):
        if staking.get(key) is not None:
            features[key] = _safe(staking[key])


def _safe(value):
    """Reduce a value to a JSON-safe scalar/list/dict. Anything exotic becomes its
    string form so a single odd field never breaks the whole record."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return str(value)
