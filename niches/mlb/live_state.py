"""In-game live-state fingerprint for re-pricing live props.

Single responsibility: turn the data source's live game state (inning, outs,
pitch count, current pitcher, score) into (1) a metadata patch the models can
read and (2) a compact fingerprint that moves when something MATERIAL changes
mid-game — the new inning, a meaningful jump in the starter's pitch count, a
pitching change (quick hook), or a score swing. The re-price layer compares
fingerprints to decide whether a live K-over (or any live prop) deserves a fresh
price.

Pitch count is bucketed so a fresh price fires on real workload milestones
(every ~15 pitches) rather than on every single pitch. Pure shaping over the
fetched dict — no prediction math. Never raises.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Re-price granularity on the starter's pitch count: a new price every time the
# count crosses another bucket (15 pitches). Coarse enough not to thrash, fine
# enough to catch a starter nearing a pitch limit (the K-over decision driver).
_PITCH_BUCKET = 15


def fetch_live_state(game_pk, context: dict) -> dict | None:
    """The data source's live state for a game, or None when unavailable."""
    api = context.get("mlb_stats_api")
    if api is None or game_pk is None or not hasattr(api, "get_game_live_state"):
        return None
    try:
        return api.get_game_live_state(int(game_pk))
    except Exception as exc:  # noqa: BLE001
        log.info("mlb live_state: fetch failed for pk=%s: %s", game_pk, exc)
        return None


def live_state_patch(game: dict, meta: dict, context: dict) -> dict:
    """Metadata patch exposing live in-game state to the models, or ``{}``.

    Only stamps fields when the game is actually live — a pregame/final feed adds
    nothing. The strikeout model can read ``live_pitch_count`` /
    ``live_current_pitcher_id`` to detect that the prop's pitcher has been pulled
    (no further Ks possible) or is deep into his count."""
    pk = (game or meta or {}).get("matched_game_pk") or (game or {}).get("game_id")
    state = fetch_live_state(pk, context)
    if not state or not state.get("is_live"):
        return {}
    patch = {
        "live_inning": state.get("inning"),
        "live_inning_state": state.get("inning_state"),
        "live_outs": state.get("outs"),
        "live_home_score": state.get("home_score"),
        "live_away_score": state.get("away_score"),
        "live_current_pitcher_id": state.get("current_pitcher_id"),
        "live_pitch_count": state.get("current_pitcher_pitches"),
    }
    # Flag when the prop's own pitcher is no longer on the mound (a pitcher prop
    # whose subject has been pulled can earn no more strikeouts).
    subj = meta.get("subject_player_id")
    cur = state.get("current_pitcher_id")
    if subj and cur and int(subj) != int(cur):
        patch["subject_pitcher_removed"] = True
    return {k: v for k, v in patch.items() if v is not None or k ==
            "subject_pitcher_removed"}


def live_state_fingerprint(state: dict | None, meta: dict | None = None) -> dict | None:
    """A compact, change-detecting fingerprint of live state, or None when the
    game isn't live. Pitch count is bucketed so re-price fires on workload
    milestones, not every pitch."""
    if not state or not state.get("is_live"):
        return None
    pitches = state.get("current_pitcher_pitches")
    bucket = int(pitches) // _PITCH_BUCKET if isinstance(pitches, int) else None
    return {
        "inning": state.get("inning"),
        "inning_state": state.get("inning_state"),
        "pitcher_id": state.get("current_pitcher_id"),
        "pitch_bucket": bucket,
        # A list, not a tuple: this fingerprint is persisted to system_state as
        # JSON and re-read, where a tuple would deserialize to a list and read as
        # a spurious change every cycle.
        "score": [state.get("home_score"), state.get("away_score")],
    }
